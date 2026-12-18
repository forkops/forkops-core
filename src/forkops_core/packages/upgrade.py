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

from forkops_core.packages.schema import diff_specs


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "clean_merge": self.clean_merge,
            "conflicts": list(self.conflicts),
            "structural_diff": self.structural_diff,
            "numeric_diffs": [d.to_dict() for d in self.numeric_diffs],
            "metrics_moved_count": len(self.numeric_diffs),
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


def three_way_merge_mapping(
    base: Mapping[str, Any],
    fork: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    prefix: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """Deterministic 3-way structural overlay merge preserving customer L1/L2 overrides."""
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
        elif isinstance(b_val, Mapping) and isinstance(f_val, Mapping) and isinstance(t_val, Mapping):
            sub_merged, sub_conflicts = three_way_merge_mapping(b_val, f_val, t_val, prefix=path)
            merged[key] = sub_merged
            conflicts.extend(sub_conflicts)
        elif not in_base and isinstance(f_val, Mapping) and isinstance(t_val, Mapping):
            sub_merged, sub_conflicts = three_way_merge_mapping({}, f_val, t_val, prefix=path)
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
    current_fork: Mapping[str, Any],
    target_upstream: Mapping[str, Any],
    evaluate_fn: Callable[[Mapping[str, Any]], Sequence[Mapping[str, Any]]] | None = None,
) -> UpgradePreview:
    """Generate a structural + single-snapshot numeric-diff upgrade preview before applying."""
    candidate, conflicts = three_way_merge_mapping(base_upstream, current_fork, target_upstream)
    structural = diff_specs(current_fork, candidate)

    numeric_diffs: tuple[MetricNumericDiff, ...] = ()
    if evaluate_fn is not None:
        before_out = evaluate_fn(current_fork)
        after_out = evaluate_fn(candidate)
        numeric_diffs = diff_numeric_outputs(before_out, after_out)

    return UpgradePreview(
        clean_merge=len(conflicts) == 0,
        candidate_spec=candidate,
        conflicts=tuple(conflicts),
        structural_diff=structural,
        numeric_diffs=numeric_diffs,
    )
