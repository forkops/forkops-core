"""Sparse ID-keyed package overrides, lossless Git YAML helpers, and run-lineage digests.

Implements ForkOps 17 Milestone 3 (FR-DEF-604 through FR-DEF-608 / AC-DEF-2):
  1. Computes minimal, deterministic, ID-keyed `overrides` JSONB alongside compiled
     `definition` on `public.workspace_package_versions`:
       - `config_overrides`: recursive diff of `config`
       - `rules_added` / `rules_modified` / `rules_disabled`: keyed by stable rule `id`
       - `slot_bindings`: keyed by `slot_name`
       - `queries_overrides`: keyed by query name
       - `views_overrides`: keyed by view `id` (with block-level `id` diffs)
       - `workflows_overrides`: keyed by workflow `id`
       - `meta_overrides`: changed manifest/meta fields
  2. Guarantees lossless round-trip:
       `apply_spec_overrides(base_spec, compute_spec_overrides(base_spec, fork_spec))`
       reconstructs `fork_spec` exactly.
  3. Provides `compute_applied_rules_digest(...)` (SHA-256 of effective config + rules +
     bound slot SQL) for `public.package_runs` provenance lineage.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

OVERRIDE_SCHEMA_VERSION = 1
DELETED_SENTINEL: dict[str, bool] = {"__deleted__": True}

_META_FIELDS: tuple[str, ...] = (
    "schema_version",
    "title",
    "summary",
    "when_to_use",
    "extends",
    "parent",
    "pipeline",
    "starter_metrics",
    "base_views",
    "theme",
    "params",
    "outputs",
    "scenarios",
)


def _is_deleted_sentinel(value: Any) -> bool:
    return isinstance(value, Mapping) and len(value) == 1 and value.get("__deleted__") is True


def _canonical_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value.normalize()) if value.is_finite() else None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _canonical_json_value(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonical_json_value(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_canonical_json_value(v) for v in value), key=lambda x: json.dumps(x, sort_keys=True))
    return str(value)


def _diff_mapping(base: Mapping[str, Any], fork: Mapping[str, Any]) -> dict[str, Any]:
    """Compute a minimal recursive sparse diff from `base` to `fork` using `DELETED_SENTINEL`."""
    diff: dict[str, Any] = {}
    all_keys = sorted(set(base.keys()) | set(fork.keys()), key=str)
    for key in all_keys:
        in_base = key in base
        in_fork = key in fork
        if in_base and not in_fork:
            diff[str(key)] = deepcopy(DELETED_SENTINEL)
            continue
        if not in_base and in_fork:
            diff[str(key)] = deepcopy(fork[key])
            continue
        b_val = base[key]
        f_val = fork[key]
        if b_val == f_val:
            continue
        if isinstance(b_val, Mapping) and isinstance(f_val, Mapping):
            sub = _diff_mapping(b_val, f_val)
            if sub:
                diff[str(key)] = sub
        else:
            diff[str(key)] = deepcopy(f_val)
    return diff


def _apply_mapping_diff(base: Mapping[str, Any], diff: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a sparse recursive diff produced by `_diff_mapping` onto `base`."""
    out = deepcopy(dict(base))
    for key, patch_val in diff.items():
        if _is_deleted_sentinel(patch_val):
            out.pop(key, None)
        elif isinstance(patch_val, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _apply_mapping_diff(out[key], patch_val)
        else:
            out[key] = deepcopy(patch_val)
    return out


def _index_by_id(items: Sequence[Mapping[str, Any]] | None, id_field: str = "id") -> tuple[list[str], dict[str, dict[str, Any]]]:
    order: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for item in items or ():
        if not isinstance(item, Mapping):
            continue
        raw_id = str(item.get(id_field) or "").strip()
        if not raw_id:
            continue
        if raw_id not in by_id:
            order.append(raw_id)
        by_id[raw_id] = deepcopy(dict(item))
    return order, by_id


def _diff_view_entry(base_view: Mapping[str, Any], fork_view: Mapping[str, Any]) -> dict[str, Any]:
    """Diff a single view entry, keying `blocks` by block `id` for surgical upgrades."""
    b_copy = deepcopy(dict(base_view))
    f_copy = deepcopy(dict(fork_view))
    b_blocks = b_copy.pop("blocks", None)
    f_blocks = f_copy.pop("blocks", None)

    diff = _diff_mapping(b_copy, f_copy)
    if b_blocks != f_blocks:
        if isinstance(b_blocks, list) and isinstance(f_blocks, list):
            b_order, b_map = _index_by_id(b_blocks, "id")
            f_order, f_map = _index_by_id(f_blocks, "id")
            if len(b_map) == len(b_blocks) and len(f_map) == len(f_blocks):
                blocks_ov: dict[str, Any] = {}
                for bid in sorted(set(b_map) | set(f_map)):
                    if bid in b_map and bid not in f_map:
                        blocks_ov[bid] = deepcopy(DELETED_SENTINEL)
                    elif bid not in b_map and bid in f_map:
                        blocks_ov[bid] = {"__added__": True, **deepcopy(f_map[bid])}
                    elif b_map[bid] != f_map[bid]:
                        blocks_ov[bid] = _diff_mapping(b_map[bid], f_map[bid])
                if blocks_ov:
                    diff["blocks_overrides"] = blocks_ov
                expected_order = [bid for bid in b_order if bid in f_map] + [bid for bid in f_order if bid not in b_map]
                if f_order != expected_order:
                    diff["block_order"] = list(f_order)
            else:
                diff["blocks"] = deepcopy(f_blocks)
        elif f_blocks is None:
            diff["blocks"] = deepcopy(DELETED_SENTINEL)
        else:
            diff["blocks"] = deepcopy(f_blocks)
    return diff


def _apply_view_override(base_view: Mapping[str, Any], ov: Mapping[str, Any]) -> dict[str, Any]:
    ov_copy = deepcopy(dict(ov))
    blocks_ov = ov_copy.pop("blocks_overrides", None)
    block_order = ov_copy.pop("block_order", None)

    merged = _apply_mapping_diff(base_view, ov_copy)
    if isinstance(blocks_ov, Mapping) or isinstance(block_order, list):
        base_blocks = list(merged.get("blocks") or [])
        b_order, b_map = _index_by_id(base_blocks, "id")
        added_order: list[str] = []
        for bid, bpatch in (blocks_ov or {}).items():
            if _is_deleted_sentinel(bpatch):
                b_map.pop(bid, None)
            elif isinstance(bpatch, Mapping) and bpatch.get("__added__") is True:
                clean_blk = {k: deepcopy(v) for k, v in bpatch.items() if k != "__added__"}
                clean_blk.setdefault("id", bid)
                b_map[bid] = clean_blk
                if bid not in b_order:
                    added_order.append(bid)
            elif isinstance(bpatch, Mapping) and bid in b_map:
                b_map[bid] = _apply_mapping_diff(b_map[bid], bpatch)
            elif isinstance(bpatch, Mapping):
                clean_blk = deepcopy(dict(bpatch))
                clean_blk.setdefault("id", bid)
                b_map[bid] = clean_blk
                if bid not in b_order:
                    added_order.append(bid)

        if isinstance(block_order, list):
            final_order = [bid for bid in block_order if bid in b_map]
            for bid in [*b_order, *added_order]:
                if bid in b_map and bid not in final_order:
                    final_order.append(bid)
        else:
            final_order = [bid for bid in b_order if bid in b_map] + [bid for bid in added_order if bid in b_map]
        merged["blocks"] = [b_map[bid] for bid in final_order]
    return merged


def compute_spec_overrides(
    base_spec: Mapping[str, Any] | None,
    fork_spec: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute sparse ID-keyed overrides describing `fork_spec` relative to `base_spec`."""
    base = dict(base_spec or {})
    fork = dict(fork_spec)

    overrides: dict[str, Any] = {
        "override_schema_version": OVERRIDE_SCHEMA_VERSION,
    }
    parent_ref = str(fork.get("extends") or fork.get("parent") or "").strip()
    if parent_ref:
        overrides["parent"] = parent_ref

    # 1. Config overrides (sparse recursive diff)
    base_cfg = base.get("config") if isinstance(base.get("config"), Mapping) else {}
    fork_cfg = fork.get("config") if isinstance(fork.get("config"), Mapping) else {}
    config_overrides = _diff_mapping(base_cfg, fork_cfg)
    if config_overrides:
        overrides["config_overrides"] = config_overrides

    # 2. Rules overrides keyed by stable rule `id`
    base_rule_order, base_rules = _index_by_id(base.get("rules"), "id")
    fork_rule_order, fork_rules = _index_by_id(fork.get("rules"), "id")
    rules_added: list[dict[str, Any]] = []
    rules_modified: dict[str, dict[str, Any]] = {}
    rules_disabled: list[str] = []
    rules_removed: list[str] = []

    for rid in fork_rule_order:
        f_rule = fork_rules[rid]
        if rid not in base_rules:
            rules_added.append(deepcopy(f_rule))
        else:
            b_rule = base_rules[rid]
            if b_rule != f_rule:
                b_enabled = bool(b_rule.get("enabled", True))
                f_enabled = bool(f_rule.get("enabled", True))
                r_diff = _diff_mapping(b_rule, f_rule)
                if b_enabled and not f_enabled and set(r_diff.keys()) == {"enabled"}:
                    rules_disabled.append(rid)
                else:
                    rules_modified[rid] = r_diff
                    if b_enabled and not f_enabled:
                        rules_disabled.append(rid)

    for rid in base_rule_order:
        if rid not in fork_rules:
            rules_disabled.append(rid)
            rules_removed.append(rid)

    if rules_added:
        overrides["rules_added"] = rules_added
    if rules_modified:
        overrides["rules_modified"] = rules_modified
    if rules_disabled:
        overrides["rules_disabled"] = list(dict.fromkeys(rules_disabled))
    if rules_removed:
        overrides["rules_removed"] = rules_removed
    expected_rule_order = [rid for rid in base_rule_order if rid in fork_rules] + [
        rid for rid in fork_rule_order if rid not in base_rules
    ]
    if fork_rule_order != expected_rule_order:
        overrides["rules_order"] = list(fork_rule_order)

    # 3. Slot bindings keyed by `slot_name`
    base_slots = base.get("slots") if isinstance(base.get("slots"), Mapping) else {}
    fork_slots = fork.get("slots") if isinstance(fork.get("slots"), Mapping) else {}
    slot_bindings: dict[str, Any] = {}
    for slot_name in sorted(set(base_slots) | set(fork_slots), key=str):
        if slot_name in base_slots and slot_name not in fork_slots:
            slot_bindings[str(slot_name)] = None
        elif fork_slots.get(slot_name) != base_slots.get(slot_name):
            slot_bindings[str(slot_name)] = deepcopy(fork_slots[slot_name])
    if slot_bindings:
        overrides["slot_bindings"] = slot_bindings

    # 4. Queries overrides keyed by query name
    base_queries = base.get("queries") if isinstance(base.get("queries"), Mapping) else {}
    fork_queries = fork.get("queries") if isinstance(fork.get("queries"), Mapping) else {}
    queries_overrides: dict[str, Any] = {}
    for qname in sorted(set(base_queries) | set(fork_queries), key=str):
        if qname in base_queries and qname not in fork_queries:
            queries_overrides[str(qname)] = deepcopy(DELETED_SENTINEL)
        elif fork_queries.get(qname) != base_queries.get(qname):
            queries_overrides[str(qname)] = deepcopy(fork_queries[qname])
    if queries_overrides:
        overrides["queries_overrides"] = queries_overrides

    # 5. Views overrides keyed by view `id`
    base_view_order, base_views = _index_by_id(base.get("views"), "id")
    fork_view_order, fork_views = _index_by_id(fork.get("views"), "id")
    views_overrides: dict[str, Any] = {}
    for vid in sorted(set(base_views) | set(fork_views)):
        if vid in base_views and vid not in fork_views:
            views_overrides[vid] = deepcopy(DELETED_SENTINEL)
        elif vid not in base_views and vid in fork_views:
            views_overrides[vid] = {"__added__": True, **deepcopy(fork_views[vid])}
        elif base_views[vid] != fork_views[vid]:
            vdiff = _diff_view_entry(base_views[vid], fork_views[vid])
            if vdiff:
                views_overrides[vid] = vdiff
    if views_overrides:
        overrides["views_overrides"] = views_overrides
    expected_view_order = [vid for vid in base_view_order if vid in fork_views] + [
        vid for vid in fork_view_order if vid not in base_views
    ]
    if fork_view_order != expected_view_order:
        overrides["view_order"] = list(fork_view_order)

    # 6. Workflows overrides keyed by workflow `id`
    base_wf_order, base_wfs = _index_by_id(base.get("workflows"), "id")
    fork_wf_order, fork_wfs = _index_by_id(fork.get("workflows"), "id")
    workflows_overrides: dict[str, Any] = {}
    for wid in sorted(set(base_wfs) | set(fork_wfs)):
        if wid in base_wfs and wid not in fork_wfs:
            workflows_overrides[wid] = deepcopy(DELETED_SENTINEL)
        elif wid not in base_wfs and wid in fork_wfs:
            workflows_overrides[wid] = {"__added__": True, **deepcopy(fork_wfs[wid])}
        elif base_wfs[wid] != fork_wfs[wid]:
            wdiff = _diff_mapping(base_wfs[wid], fork_wfs[wid])
            if wdiff:
                workflows_overrides[wid] = wdiff
    if workflows_overrides:
        overrides["workflows_overrides"] = workflows_overrides
    expected_wf_order = [wid for wid in base_wf_order if wid in fork_wfs] + [
        wid for wid in fork_wf_order if wid not in base_wfs
    ]
    if fork_wf_order != expected_wf_order:
        overrides["workflow_order"] = list(fork_wf_order)

    # 7. Meta overrides (changed top-level metadata fields)
    base_meta = {k: base[k] for k in _META_FIELDS if k in base}
    fork_meta = {k: fork[k] for k in _META_FIELDS if k in fork}
    meta_overrides = _diff_mapping(base_meta, fork_meta)
    if meta_overrides:
        overrides["meta_overrides"] = meta_overrides

    # Preserve any additional top-level keys not explicitly modeled above (forward compatibility)
    handled = set(_META_FIELDS) | {"config", "rules", "slots", "queries", "views", "workflows"}
    extra_base = {k: v for k, v in base.items() if k not in handled}
    extra_fork = {k: v for k, v in fork.items() if k not in handled}
    extra_diff = _diff_mapping(extra_base, extra_fork)
    if extra_diff:
        overrides["extra_overrides"] = extra_diff

    return overrides


def apply_spec_overrides(
    base_spec: Mapping[str, Any] | None,
    overrides: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Reconstruct a full compiled PackageV2 spec by applying sparse ID-keyed `overrides` onto `base_spec`."""
    spec = deepcopy(dict(base_spec or {}))
    if not isinstance(overrides, Mapping):
        return spec

    # 1. Meta & extra overrides
    if isinstance(overrides.get("meta_overrides"), Mapping):
        spec = _apply_mapping_diff(spec, overrides["meta_overrides"])
    if isinstance(overrides.get("extra_overrides"), Mapping):
        spec = _apply_mapping_diff(spec, overrides["extra_overrides"])

    # 2. Config overrides
    if isinstance(overrides.get("config_overrides"), Mapping):
        base_cfg = spec.get("config") if isinstance(spec.get("config"), Mapping) else {}
        merged_cfg = _apply_mapping_diff(base_cfg, overrides["config_overrides"])
        if merged_cfg or "config" in spec:
            spec["config"] = merged_cfg

    # 3. Rules overrides keyed by rule `id`
    has_rule_ops = any(
        overrides.get(k)
        for k in ("rules_added", "rules_modified", "rules_disabled", "rules_removed", "rules_order")
    )
    if has_rule_ops:
        base_order, rules_map = _index_by_id(spec.get("rules"), "id")
        removed_set = {str(rid) for rid in (overrides.get("rules_removed") or ()) if str(rid).strip()}
        disabled_set = {str(rid) for rid in (overrides.get("rules_disabled") or ()) if str(rid).strip()}

        for rid in removed_set:
            rules_map.pop(rid, None)

        for rid in disabled_set:
            if rid in rules_map:
                rules_map[rid]["enabled"] = False

        if isinstance(overrides.get("rules_modified"), Mapping):
            for rid, rpatch in overrides["rules_modified"].items():
                if rid in rules_map and isinstance(rpatch, Mapping):
                    rules_map[rid] = _apply_mapping_diff(rules_map[rid], rpatch)
                elif isinstance(rpatch, Mapping):
                    entry = deepcopy(dict(rpatch))
                    entry.setdefault("id", str(rid))
                    rules_map[str(rid)] = entry

        added_order: list[str] = []
        for added in overrides.get("rules_added") or ():
            if isinstance(added, Mapping) and added.get("id"):
                rid = str(added["id"]).strip()
                rules_map[rid] = deepcopy(dict(added))
                if rid not in base_order and rid not in added_order:
                    added_order.append(rid)

        explicit_order = overrides.get("rules_order")
        if isinstance(explicit_order, list):
            final_order = [str(rid) for rid in explicit_order if str(rid) in rules_map]
            for rid in [*base_order, *added_order]:
                if rid in rules_map and rid not in final_order:
                    final_order.append(rid)
        else:
            final_order = [rid for rid in base_order if rid in rules_map] + [
                rid for rid in added_order if rid in rules_map
            ]
        final_rules = [rules_map[rid] for rid in final_order]
        if final_rules:
            spec["rules"] = final_rules
        else:
            spec.pop("rules", None)

    # 4. Slot bindings keyed by `slot_name`
    if isinstance(overrides.get("slot_bindings"), Mapping):
        slots = deepcopy(dict(spec.get("slots") or {}))
        for slot_name, qref in overrides["slot_bindings"].items():
            if qref is None or _is_deleted_sentinel(qref):
                slots.pop(slot_name, None)
            else:
                slots[str(slot_name)] = deepcopy(qref)
        if slots:
            spec["slots"] = slots
        else:
            spec.pop("slots", None)

    # 5. Queries overrides keyed by query name
    if isinstance(overrides.get("queries_overrides"), Mapping):
        queries = deepcopy(dict(spec.get("queries") or {}))
        for qname, qdef in overrides["queries_overrides"].items():
            if qdef is None or _is_deleted_sentinel(qdef):
                queries.pop(qname, None)
            else:
                queries[str(qname)] = deepcopy(qdef)
        if queries:
            spec["queries"] = queries
        else:
            spec.pop("queries", None)

    # 6. Views overrides keyed by view `id`
    if isinstance(overrides.get("views_overrides"), Mapping) or isinstance(overrides.get("view_order"), list):
        base_order, views_map = _index_by_id(spec.get("views"), "id")
        added_order = []
        for vid, vpatch in (overrides.get("views_overrides") or {}).items():
            if _is_deleted_sentinel(vpatch):
                views_map.pop(vid, None)
            elif isinstance(vpatch, Mapping) and vpatch.get("__added__") is True:
                clean_v = {k: deepcopy(v) for k, v in vpatch.items() if k != "__added__"}
                clean_v.setdefault("id", vid)
                views_map[vid] = clean_v
                if vid not in base_order:
                    added_order.append(vid)
            elif isinstance(vpatch, Mapping) and vid in views_map:
                views_map[vid] = _apply_view_override(views_map[vid], vpatch)
            elif isinstance(vpatch, Mapping):
                clean_v = deepcopy(dict(vpatch))
                clean_v.setdefault("id", vid)
                views_map[vid] = clean_v
                if vid not in base_order:
                    added_order.append(vid)

        explicit_order = overrides.get("view_order")
        if isinstance(explicit_order, list):
            final_order = [str(vid) for vid in explicit_order if str(vid) in views_map]
            for vid in [*base_order, *added_order]:
                if vid in views_map and vid not in final_order:
                    final_order.append(vid)
        else:
            final_order = [vid for vid in base_order if vid in views_map] + [
                vid for vid in added_order if vid in views_map
            ]
        final_views = [views_map[vid] for vid in final_order]
        if final_views or "views" in spec:
            spec["views"] = final_views

    # 7. Workflows overrides keyed by workflow `id`
    if isinstance(overrides.get("workflows_overrides"), Mapping) or isinstance(overrides.get("workflow_order"), list):
        base_order, wfs_map = _index_by_id(spec.get("workflows"), "id")
        added_order = []
        for wid, wpatch in (overrides.get("workflows_overrides") or {}).items():
            if _is_deleted_sentinel(wpatch):
                wfs_map.pop(wid, None)
            elif isinstance(wpatch, Mapping) and wpatch.get("__added__") is True:
                clean_w = {k: deepcopy(v) for k, v in wpatch.items() if k != "__added__"}
                clean_w.setdefault("id", wid)
                wfs_map[wid] = clean_w
                if wid not in base_order:
                    added_order.append(wid)
            elif isinstance(wpatch, Mapping) and wid in wfs_map:
                wfs_map[wid] = _apply_mapping_diff(wfs_map[wid], wpatch)
            elif isinstance(wpatch, Mapping):
                clean_w = deepcopy(dict(wpatch))
                clean_w.setdefault("id", wid)
                wfs_map[wid] = clean_w
                if wid not in base_order:
                    added_order.append(wid)

        explicit_order = overrides.get("workflow_order")
        if isinstance(explicit_order, list):
            final_order = [str(wid) for wid in explicit_order if str(wid) in wfs_map]
            for wid in [*base_order, *added_order]:
                if wid in wfs_map and wid not in final_order:
                    final_order.append(wid)
        else:
            final_order = [wid for wid in base_order if wid in wfs_map] + [
                wid for wid in added_order if wid in wfs_map
            ]
        final_wfs = [wfs_map[wid] for wid in final_order]
        if final_wfs or "workflows" in spec:
            spec["workflows"] = final_wfs

    return spec


def has_meaningful_overrides(overrides: Mapping[str, Any] | None) -> bool:
    """Return True when `overrides` contains at least one customization beyond schema/parent headers."""
    if not isinstance(overrides, Mapping):
        return False
    ignore = {"override_schema_version", "parent"}
    return any(bool(v) for k, v in overrides.items() if k not in ignore)


def dump_overrides_yaml(overrides: Mapping[str, Any]) -> str:
    return yaml.safe_dump(
        _canonical_json_value(dict(overrides)),
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )


def load_overrides_yaml(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return None
    parsed = yaml.safe_load(text)
    if parsed is None:
        return None
    if not isinstance(parsed, Mapping):
        raise ValueError(f"Expected a YAML mapping in {path.name}")
    return deepcopy(dict(parsed))


def dump_rules_yaml(rules: Sequence[Mapping[str, Any]]) -> str:
    return yaml.safe_dump(
        {"rules": [_canonical_json_value(dict(r)) for r in rules]},
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )


def load_rules_yaml(path: Path) -> list[dict[str, Any]] | None:
    """Load `rules.yaml` supporting either top-level `{rules: [...]}` or bare YAML list `[...]`."""
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return []
    parsed = yaml.safe_load(text)
    if parsed is None:
        return []
    if isinstance(parsed, list):
        raw_rules = parsed
    elif isinstance(parsed, Mapping):
        raw_rules = parsed.get("rules")
        if raw_rules is None:
            return []
        if not isinstance(raw_rules, list):
            raise ValueError(f"Expected 'rules' to be a YAML list in {path.name}")
    else:
        raise ValueError(f"Expected a YAML list or {{rules: [...]}} mapping in {path.name}")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_rules):
        if not isinstance(item, Mapping):
            raise ValueError(f"Rule entry #{idx + 1} in {path.name} must be a mapping")
        out.append(deepcopy(dict(item)))
    return out


def extract_bound_slot_sql(spec: Mapping[str, Any] | None) -> dict[str, str]:
    """Return `{slot_name: normalized_sql}` for every SQL slot or legacy SQL compute hook in `spec`."""
    if not isinstance(spec, Mapping):
        return {}
    queries = spec.get("queries") if isinstance(spec.get("queries"), Mapping) else {}

    def _sql_for(qref: Any) -> str | None:
        if isinstance(qref, Mapping):
            qref = qref.get("query_ref") or qref.get("query")
        if not isinstance(qref, str) or not qref.strip():
            return None
        qdef = queries.get(qref.strip())
        if isinstance(qdef, str):
            return qdef.strip()
        if isinstance(qdef, Mapping) and isinstance(qdef.get("sql"), str):
            return qdef["sql"].strip()
        return None

    slot_sql: dict[str, str] = {}
    slots = spec.get("slots")
    if isinstance(slots, Mapping):
        for slot_name, qref in sorted(slots.items()):
            sql_text = _sql_for(qref)
            if sql_text:
                slot_sql[str(slot_name)] = sql_text

    # Legacy Layer-3 SQL hooks (backwards-compatible until all forks migrate to `slots:`)
    cfg = spec.get("config")
    if isinstance(cfg, Mapping):
        legacy_pairs: list[tuple[str, Any]] = [
            ("deal_scope", cfg.get("deal_filter_query")),
            ("stage_weights", cfg.get("stage_weights_query")),
        ]
        if isinstance(cfg.get("scope"), Mapping):
            legacy_pairs.append(("deal_scope", cfg["scope"].get("deal_filter_query")))
        if isinstance(cfg.get("coverage"), Mapping):
            legacy_pairs.append(("stage_weights", cfg["coverage"].get("stage_weights_query")))
        if isinstance(cfg.get("pacing"), Mapping) and isinstance(cfg["pacing"].get("curve"), Mapping):
            curve = cfg["pacing"]["curve"]
            if curve.get("type") == "sql_query":
                legacy_pairs.append(("pacing_curve", curve.get("query_ref")))
        for slot_name, qref in legacy_pairs:
            if slot_name not in slot_sql:
                sql_text = _sql_for(qref)
                if sql_text:
                    slot_sql[slot_name] = sql_text
        if isinstance(cfg.get("custom_play_queries"), Sequence) and not isinstance(
            cfg.get("custom_play_queries"), (str, bytes)
        ):
            for idx, qref in enumerate(cfg["custom_play_queries"]):
                sql_text = _sql_for(qref)
                if sql_text:
                    slot_sql[f"custom_play_{idx}"] = sql_text

    return dict(sorted(slot_sql.items()))


def compute_applied_rules_digest(
    *,
    rulebook_version: int | None = None,
    effective_config: Mapping[str, Any] | None = None,
    effective_rules: Sequence[Mapping[str, Any]] | None = None,
    slot_sql: Mapping[str, str] | None = None,
) -> str:
    """Compute a deterministic 64-hex SHA-256 digest of effective config + rules + bound slot SQL."""
    payload = {
        "rulebook_version": int(rulebook_version) if rulebook_version is not None else None,
        "effective_config": _canonical_json_value(dict(effective_config or {})),
        "effective_rules": [_canonical_json_value(dict(r)) for r in (effective_rules or ()) if isinstance(r, Mapping)],
        "slot_sql": {
            str(k): str(v).strip()
            for k, v in sorted((slot_sql or {}).items(), key=lambda kv: str(kv[0]))
            if v is not None and str(v).strip()
        },
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_run_lineage(
    *,
    spec: Mapping[str, Any],
    effective_config: Mapping[str, Any] | None = None,
    rulebook_version: int | None = None,
    effective_rules: Sequence[Mapping[str, Any]] | None = None,
    parent_package_version: str | None = None,
    rule_impacts: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    slot_sql: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Assemble the complete `public.package_runs` provenance lineage dict."""
    parent_ver = (
        str(parent_package_version).strip()
        if parent_package_version
        else (str(spec.get("extends") or spec.get("parent") or "").strip() or None)
    )
    resolved_slot_sql = dict(slot_sql) if slot_sql is not None else extract_bound_slot_sql(spec)
    rules_list = list(effective_rules) if effective_rules is not None else list(spec.get("rules") or ())
    digest = compute_applied_rules_digest(
        rulebook_version=rulebook_version,
        effective_config=effective_config if effective_config is not None else (spec.get("config") or {}),
        effective_rules=rules_list,
        slot_sql=resolved_slot_sql,
    )
    return {
        "rulebook_version": int(rulebook_version) if rulebook_version is not None else None,
        "parent_package_version": parent_ver,
        "applied_rules_digest": digest,
        "rule_impacts": _canonical_json_value(rule_impacts) if rule_impacts is not None else None,
    }
