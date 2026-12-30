"""Safe Upstream Package Upgrade & Single-Snapshot Numeric-Diff Preview Engine.

Implements Constitution 03 §4:
  1. Never silently overwrites a fork's pinned upstream SHA in `forkops.lock`.
  2. Performs a 3-way structural overlay merge (`base_upstream`, `current_fork`, `target_upstream`)
     detecting clean L1/L2 merges vs. explicit conflicts.
  3. Runs old fork vs. candidate upgraded fork against the EXACT SAME pinned historical
     snapshot inside one repeatable-read evaluation pass, returning a penny-exact Decimal
     numeric diff of every official metric that moved.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from forkops_core.packages.overrides import apply_spec_overrides, compute_spec_overrides
from forkops_core.packages.schema import diff_specs

# Lists whose elements carry a stable identifier for ID-keyed 3-way override merging.
_ID_KEYED_LIST_FIELDS: dict[str, tuple[str, bool]] = {
    # field_name -> (id_key, strict_item_conflict)
    # strict_item_conflict=True flags a conflict whenever BOTH upstream and fork modified
    # the same rule ID (even on different sub-fields) so condition/action drift never silently mixes.
    "rules": ("id", True),
    "views": ("id", False),
    "blocks": ("id", False),
    "local_controls": ("id", False),
    "workflows": ("id", False),
    "params": ("name", False),
    "outputs": ("id", False),
    "scenarios": ("id", False),
}


@dataclass(frozen=True)
class MetricNumericDiff:
    output_id: str
    row_key: str
    field_name: str
    before: Decimal | None
    after: Decimal | None
    delta: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_id": self.output_id,
            "row_key": self.row_key,
            "field": self.field_name,
            "before": str(self.before) if self.before is not None else None,
            "after": str(self.after) if self.after is not None else None,
            "delta": str(self.delta) if self.delta is not None else None,
        }


@dataclass(frozen=True)
class UpgradePreview:
    clean_merge: bool
    candidate_spec: dict[str, Any]
    conflicts: tuple[str, ...] = field(default_factory=tuple)
    structural_diff: dict[str, Any] = field(default_factory=dict)
    numeric_diffs: tuple[MetricNumericDiff, ...] = field(default_factory=tuple)
    rebased_overrides: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "clean_merge": self.clean_merge,
            "conflicts": list(self.conflicts),
            "structural_diff": self.structural_diff,
            "numeric_diffs": [d.to_dict() for d in self.numeric_diffs],
            "metrics_moved_count": len(self.numeric_diffs),
            "rebased_overrides": self.rebased_overrides,
        }


def _to_dec(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, (int, float)):
        try:
            d = Decimal(str(value))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _can_index_id_list(items: Any, id_key: str) -> bool:
    if items is None:
        return True
    if not isinstance(items, list):
        return False
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            return False
        ident = str(item.get(id_key) or "").strip()
        if not ident or ident in seen:
            return False
        seen.add(ident)
    return True


def three_way_merge_id_list(
    base_list: Sequence[Mapping[str, Any]] | None,
    fork_list: Sequence[Mapping[str, Any]] | None,
    target_list: Sequence[Mapping[str, Any]] | None,
    *,
    id_key: str = "id",
    prefix: str = "",
    strict_item_conflict: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Deterministic ID-keyed 3-way merge for lists of objects (`rules`, `views`, `blocks`, `workflows`, etc.).

    - Independent upstream additions/modifications on ID `A` merge cleanly with fork overrides on ID `B`.
    - When upstream modifies an ID that the fork also modified or deleted/disabled, preserves the fork's
      customization and surfaces an explicit conflict at `<prefix>.<id>` (or `<prefix>.<id>.<field>`).
    """
    b_map = {str(x[id_key]).strip(): dict(x) for x in (base_list or ())}
    f_order = [str(x[id_key]).strip() for x in (fork_list or ())]
    f_map = {str(x[id_key]).strip(): dict(x) for x in (fork_list or ())}
    t_order = [str(x[id_key]).strip() for x in (target_list or ())]
    t_map = {str(x[id_key]).strip(): dict(x) for x in (target_list or ())}

    # Deterministic output order: upstream target order first, then fork-only additions in fork order.
    ordered_ids: list[str] = []
    for ident in [*t_order, *f_order]:
        if ident not in ordered_ids:
            ordered_ids.append(ident)
    for ident in b_map:
        if ident not in ordered_ids:
            ordered_ids.append(ident)

    merged_items: list[dict[str, Any]] = []
    conflicts: list[str] = []

    for ident in ordered_ids:
        item_path = f"{prefix}.{ident}" if prefix else ident
        in_b = ident in b_map
        in_f = ident in f_map
        in_t = ident in t_map
        b_val = b_map.get(ident)
        f_val = f_map.get(ident)
        t_val = t_map.get(ident)

        if in_f and in_t and f_val == t_val:
            merged_items.append(deepcopy(t_val))  # type: ignore[arg-type]
        elif not in_f and not in_t:
            # Both removed
            continue
        elif in_f and not in_b and not in_t:
            # Added exclusively in fork -> keep cleanly
            merged_items.append(deepcopy(f_val))  # type: ignore[arg-type]
        elif in_t and not in_b and not in_f:
            # Added exclusively in target upstream -> adopt cleanly
            merged_items.append(deepcopy(t_val))  # type: ignore[arg-type]
        elif in_b and in_f and in_t:
            if f_val == b_val:
                # Fork untouched -> adopt upstream change
                merged_items.append(deepcopy(t_val))  # type: ignore[arg-type]
            elif t_val == b_val:
                # Upstream untouched -> keep fork override
                merged_items.append(deepcopy(f_val))  # type: ignore[arg-type]
            elif strict_item_conflict:
                # Both upstream and fork modified the same rule ID -> surface clean conflict & preserve fork
                merged_items.append(deepcopy(f_val))  # type: ignore[arg-type]
                conflicts.append(item_path)
            else:
                # Recursively 3-way merge fields (and ID-keyed sublists such as view.blocks)
                sub_merged, sub_conflicts = three_way_merge_mapping(
                    b_val or {},
                    f_val or {},
                    t_val or {},
                    prefix=item_path,
                )
                merged_items.append(sub_merged)
                conflicts.extend(sub_conflicts)
        elif in_b and not in_f and in_t:
            # Fork deleted/removed this ID
            if t_val == b_val:
                # Upstream untouched -> preserve fork deletion cleanly
                continue
            # Upstream modified an ID the fork deleted -> surface conflict (keep fork deletion)
            conflicts.append(item_path)
        elif in_b and in_f and not in_t:
            # Upstream deleted this ID
            if f_val == b_val:
                # Fork untouched -> adopt upstream deletion cleanly
                continue
            # Fork modified an ID upstream deleted -> preserve fork item & flag conflict
            merged_items.append(deepcopy(f_val))  # type: ignore[arg-type]
            conflicts.append(item_path)
        elif not in_b and in_f and in_t:
            # Both fork and target independently added the same ID with different bodies
            if strict_item_conflict:
                merged_items.append(deepcopy(f_val))  # type: ignore[arg-type]
                conflicts.append(item_path)
            else:
                sub_merged, sub_conflicts = three_way_merge_mapping({}, f_val or {}, t_val or {}, prefix=item_path)
                merged_items.append(sub_merged)
                conflicts.extend(sub_conflicts)

    return merged_items, conflicts


def three_way_merge_mapping(
    base: Mapping[str, Any],
    fork: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    prefix: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """Deterministic ID-keyed 3-way structural overlay merge preserving customer L1/L2 overrides."""
    merged: dict[str, Any] = {}
    conflicts: list[str] = []
    all_keys = sorted(set(base.keys()) | set(fork.keys()) | set(target.keys()))

    for key in all_keys:
        path = f"{prefix}.{key}" if prefix else key
        in_base = key in base
        in_fork = key in fork
        in_target = key in target
        b_val = base.get(key)
        f_val = fork.get(key)
        t_val = target.get(key)

        if f_val == t_val:
            if in_target:
                merged[key] = deepcopy(t_val)
        elif f_val == b_val:
            # Fork untouched -> cleanly adopt upstream change (or deletion).
            if in_target:
                merged[key] = deepcopy(t_val)
        elif t_val == b_val:
            # Upstream untouched -> cleanly preserve fork customization (or deletion).
            if in_fork:
                merged[key] = deepcopy(f_val)
        elif (
            key in _ID_KEYED_LIST_FIELDS
            and _can_index_id_list(b_val, _ID_KEYED_LIST_FIELDS[key][0])
            and _can_index_id_list(f_val, _ID_KEYED_LIST_FIELDS[key][0])
            and _can_index_id_list(t_val, _ID_KEYED_LIST_FIELDS[key][0])
        ):
            id_key, strict_conflict = _ID_KEYED_LIST_FIELDS[key]
            list_merged, list_conflicts = three_way_merge_id_list(
                b_val,
                f_val,
                t_val,
                id_key=id_key,
                prefix=path,
                strict_item_conflict=strict_conflict,
            )
            if list_merged or in_fork or in_target:
                merged[key] = list_merged
            conflicts.extend(list_conflicts)
        elif isinstance(b_val, Mapping) and isinstance(f_val, Mapping) and isinstance(t_val, Mapping):
            sub_merged, sub_conflicts = three_way_merge_mapping(b_val, f_val, t_val, prefix=path)
            merged[key] = sub_merged
            conflicts.extend(sub_conflicts)
        elif not in_base and isinstance(f_val, Mapping) and isinstance(t_val, Mapping):
            sub_merged, sub_conflicts = three_way_merge_mapping({}, f_val, t_val, prefix=path)
            merged[key] = sub_merged
            conflicts.extend(sub_conflicts)
        elif (
            in_base
            and (isinstance(b_val, Mapping) or b_val is None)
            and (isinstance(f_val, Mapping) or f_val is None)
            and (isinstance(t_val, Mapping) or t_val is None)
        ):
            sub_merged, sub_conflicts = three_way_merge_mapping(
                b_val or {},
                f_val or {},
                t_val or {},
                prefix=path,
            )
            if sub_merged:
                merged[key] = sub_merged
            conflicts.extend(sub_conflicts)
        else:
            # Both fork and upstream changed the same scalar/list leaf differently -> preserve fork & flag conflict.
            if in_fork:
                merged[key] = deepcopy(f_val)
            elif in_target:
                merged[key] = deepcopy(t_val)
            if in_base or in_fork or in_target:
                conflicts.append(path)

    return merged, conflicts


def diff_numeric_outputs(
    before_outputs: Sequence[Mapping[str, Any]],
    after_outputs: Sequence[Mapping[str, Any]],
) -> tuple[MetricNumericDiff, ...]:
    """Compute penny-exact Decimal numeric diffs between two runs over the same snapshot."""
    before_by_id = {str(o.get("id")): o for o in before_outputs if o.get("id")}
    after_by_id = {str(o.get("id")): o for o in after_outputs if o.get("id")}
    diffs: list[MetricNumericDiff] = []

    for out_id in sorted(set(before_by_id) | set(after_by_id)):
        b_rows = list((before_by_id.get(out_id) or {}).get("rows") or ())
        a_rows = list((after_by_id.get(out_id) or {}).get("rows") or ())

        def _index_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
            indexed: dict[str, Mapping[str, Any]] = {}
            for idx, r in enumerate(rows):
                key = str(
                    r.get("result_key")
                    or r.get("rep")
                    or r.get("node_key")
                    or r.get("dimension_value")
                    or r.get("id")
                    or f"row_{idx}"
                )
                indexed[key] = r
            return indexed

        b_map = _index_rows(b_rows)
        a_map = _index_rows(a_rows)

        for rkey in sorted(set(b_map) | set(a_map)):
            br = b_map.get(rkey) or {}
            ar = a_map.get(rkey) or {}
            for fname in sorted(set(br.keys()) | set(ar.keys())):
                bd = _to_dec(br.get(fname))
                ad = _to_dec(ar.get(fname))
                if bd is None and ad is None:
                    continue
                if bd != ad:
                    delta = (ad - bd) if (bd is not None and ad is not None) else None
                    diffs.append(
                        MetricNumericDiff(
                            output_id=out_id,
                            row_key=rkey,
                            field_name=fname,
                            before=bd,
                            after=ad,
                            delta=delta,
                        )
                    )
    return tuple(diffs)


def preview_upgrade(
    *,
    base_upstream: Mapping[str, Any],
    current_fork: Mapping[str, Any] | None = None,
    target_upstream: Mapping[str, Any],
    fork_overrides: Mapping[str, Any] | None = None,
    evaluate_fn: Callable[[Mapping[str, Any]], Sequence[Mapping[str, Any]]] | None = None,
) -> UpgradePreview:
    """Generate an ID-keyed override-aware structural + single-snapshot numeric-diff upgrade preview.

    Callers may pass `current_fork` (full compiled fork spec) and/or sparse `fork_overrides`.
    When `current_fork` is omitted and `fork_overrides` is supplied, the fork spec is reconstructed
    from `base_upstream` + `fork_overrides` prior to 3-way merging against `target_upstream`.
    """
    if current_fork is None:
        resolved_fork = apply_spec_overrides(base_upstream, fork_overrides)
    else:
        resolved_fork = dict(current_fork)

    candidate, conflicts = three_way_merge_mapping(base_upstream, resolved_fork, target_upstream)
    structural = diff_specs(resolved_fork, candidate)
    rebased_overrides = compute_spec_overrides(target_upstream, candidate)

    numeric_diffs: tuple[MetricNumericDiff, ...] = ()
    if evaluate_fn is not None:
        before_out = evaluate_fn(resolved_fork)
        after_out = evaluate_fn(candidate)
        numeric_diffs = diff_numeric_outputs(before_out, after_out)

    return UpgradePreview(
        clean_merge=len(conflicts) == 0,
        candidate_spec=candidate,
        conflicts=tuple(conflicts),
        structural_diff=structural,
        numeric_diffs=numeric_diffs,
        rebased_overrides=rebased_overrides,
    )
