"""`forkops upgrade` — 3-way structural merge + single-snapshot REPEATABLE READ numeric diff."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from forkops_core import ABI_VERSION
from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID, LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.mcp.executor import load_official_spec
from forkops_core.packages.compiler import compute_spec_sha256, dir_to_spec, spec_to_dir
from forkops_core.packages.errors import PackageError
from forkops_core.packages.overrides import (
    dump_overrides_yaml,
    dump_rules_yaml,
    has_meaningful_overrides,
    load_overrides_yaml,
    load_rules_yaml,
)
from forkops_core.packages.registry import BASE_ENGINE_NAMES, OFFICIAL_PACKAGE_NAMES, get_base_engine
from forkops_core.packages.upgrade import preview_upgrade
from forkops_core.packages.verifier import compile_and_verify


def _extract_upstream_slug(compiled_spec: Mapping[str, Any], lock_manifest: Mapping[str, Any] | None) -> str | None:
    ext = str(compiled_spec.get("extends") or "").strip()
    if ext:
        return ext.split("@", 1)[0]
    up = (lock_manifest or {}).get("upstream")
    if isinstance(up, Mapping) and up.get("citation"):
        return str(up["citation"]).split("@", 1)[0]
    return None


def _evaluate_spec_rows(
    reader: Any,
    upstream_slug: str,
    spec: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Evaluate a candidate spec inside the caller's single REPEATABLE READ snapshot transaction."""
    if upstream_slug in BASE_ENGINE_NAMES:
        eng = get_base_engine(upstream_slug)
        if eng is not None:
            res = eng.compute_fn(reader, config=spec.get("config") or {})
            out = res.get("outputs")
            if isinstance(out, list):
                return [dict(o) for o in out if isinstance(o, Mapping)]
            if isinstance(out, Mapping):
                return [{"id": k, "rows": [v] if isinstance(v, Mapping) else []} for k, v in out.items()]
    return []


def _resolve_base_upstream(
    *,
    target: Path,
    lock_manifest: Mapping[str, Any] | None,
    target_upstream: Mapping[str, Any],
    base_upstream: Mapping[str, Any] | None = None,
    base_spec_path: Path | str | None = None,
    out: Any,
) -> Mapping[str, Any]:
    """Resolve the true 3-way merge baseline instead of unconditionally aliasing target_upstream (F-35)."""
    if base_upstream is not None:
        return dict(base_upstream)
    if base_spec_path is not None:
        p = Path(base_spec_path).resolve()
        loaded = yaml.safe_load(p.read_text(encoding="utf-8"))
        if not isinstance(loaded, Mapping):
            raise ValueError(f"--base-spec must contain a YAML mapping: {p}")
        return dict(loaded)
    cached_base = target / ".forkops" / "upstream_base.yaml"
    if cached_base.is_file():
        loaded = yaml.safe_load(cached_base.read_text(encoding="utf-8"))
        if isinstance(loaded, Mapping):
            return dict(loaded)
    upstream_meta = (lock_manifest or {}).get("upstream")
    recorded_sha = (
        str(upstream_meta.get("spec_sha256") or "").strip()
        if isinstance(upstream_meta, Mapping)
        else ""
    )
    target_sha = compute_spec_sha256(target_upstream)
    if recorded_sha:
        if recorded_sha == target_sha:
            return target_upstream
        print(
            "WARN [upgrade]: upstream spec changed since fork creation "
            f"({recorded_sha[:12]} -> {target_sha[:12]}) and .forkops/upstream_base.yaml is missing; "
            "performing conservative 3-way merge against empty baseline so conflicting keys are surfaced.",
            file=out,
        )
        return {}
    print(
        "WARN [upgrade]: legacy fork has no recorded upstream baseline (.forkops/upstream_base.yaml "
        "or upstream.spec_sha256); run `forkops upgrade --apply` or pass --base-spec to anchor future 3-way merges.",
        file=out,
    )
    return target_upstream


def run_upgrade(
    *,
    pkg_dir: Path | str = ".",
    apply_changes: bool = False,
    database_url: str | None = None,
    team_id: UUID | None = None,
    yes: bool = False,
    base_upstream: Mapping[str, Any] | None = None,
    base_spec_path: Path | str | None = None,
    target_upstream_override: Mapping[str, Any] | None = None,
    stream: Any = None,
) -> int:
    """Preview or apply a safe upstream package upgrade with exact Decimal numeric diffs."""
    out = stream or sys.stdout
    target = Path(pkg_dir).resolve()
    try:
        compiled = dir_to_spec(target, validate=True)
    except (PackageError, ValueError, OSError) as exc:
        print(f"Error compiling {target}: {exc}", file=sys.stderr)
        return 1

    upstream_slug = _extract_upstream_slug(compiled.spec, compiled.lock_manifest)
    if not upstream_slug or upstream_slug not in OFFICIAL_PACKAGE_NAMES:
        print(
            f"Error: package '{compiled.name}' does not extend an official ForkOps package.",
            file=sys.stderr,
        )
        return 2

    target_upstream = (
        dict(target_upstream_override)
        if target_upstream_override is not None
        else load_official_spec(upstream_slug)
    )
    try:
        resolved_base = _resolve_base_upstream(
            target=target,
            lock_manifest=compiled.lock_manifest,
            target_upstream=target_upstream,
            base_upstream=base_upstream,
            base_spec_path=base_spec_path,
            out=out,
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"Error loading upstream baseline: {exc}", file=sys.stderr)
        return 2

    current_fork_spec = dict(compiled.spec)
    disk_rules = load_rules_yaml(target / "rules.yaml")
    if disk_rules is not None and "rules" not in current_fork_spec and disk_rules:
        current_fork_spec["rules"] = disk_rules
    disk_overrides = load_overrides_yaml(target / "overrides.yaml")

    db_url = (database_url or os.environ.get("DATABASE_URL") or "").strip() or None
    if db_url:
        tid = team_id or UUID(os.environ.get("FORKOPS_TEAM_ID") or str(DEFAULT_LOCAL_TEAM_ID))
        pool = ConnectionPool(db_url)
        try:
            auth = LocalSingleTenantAuthProvider(team_id=tid, actor_role="owner", pool=pool)
            actor = auth.resolve_actor()
            with auth.open_reader(actor) as reader:
                preview = preview_upgrade(
                    base_upstream=resolved_base,
                    current_fork=current_fork_spec,
                    target_upstream=target_upstream,
                    fork_overrides=disk_overrides,
                    evaluate_fn=lambda s: _evaluate_spec_rows(reader, upstream_slug, s),
                )
        finally:
            pool.close()
    else:
        preview = preview_upgrade(
            base_upstream=resolved_base,
            current_fork=current_fork_spec,
            target_upstream=target_upstream,
            fork_overrides=disk_overrides,
            evaluate_fn=None,
        )

    print(
        f"Upgrade Preview for '{compiled.name}' -> upstream '{upstream_slug}@v1': "
        f"clean_merge={preview.clean_merge}, conflicts={len(preview.conflicts)}, "
        f"metrics_moved={len(preview.numeric_diffs)}",
        file=out,
    )
    if preview.conflicts:
        print("Conflicts detected:", file=out)
        for c in preview.conflicts:
            print(f"  - {c}", file=out)
    if preview.numeric_diffs:
        print("Numeric Diffs (single REPEATABLE READ snapshot):", file=out)
        for d in preview.numeric_diffs:
            print(f"  {d.output_id}.{d.row_key}.{d.field_name}: {d.before} -> {d.after} (delta={d.delta})", file=out)

    if not apply_changes:
        return 0 if preview.clean_merge else 1

    if not preview.clean_merge:
        print("Refusing to --apply upgrade while merge conflicts exist.", file=sys.stderr)
        return 1

    if not yes:
        reply = input("Apply upgraded package spec & update forkops.lock? [y/N]: ").strip().lower()
        if reply not in {"y", "yes"}:
            print("Upgrade cancelled.", file=out)
            return 0

    # Preserve declarative `rules` through 4-Gate Verify even on pre-M1 schema validators.
    candidate_rules = preview.candidate_spec.get("rules")
    verify_input = {k: v for k, v in preview.candidate_spec.items() if k != "rules"}
    report = compile_and_verify(
        preview.candidate_spec if "rules" not in preview.candidate_spec else preview.candidate_spec,
        reader=None,
    )
    if not report.ok and candidate_rules is not None:
        report = compile_and_verify(verify_input, reader=None)
    if not report.ok or report.validated_spec is None:
        print("Upgraded spec failed 4-Gate Verify.", file=sys.stderr)
        return 1

    final_spec = dict(report.validated_spec)
    if candidate_rules is not None and "rules" not in final_spec:
        final_spec["rules"] = candidate_rules

    new_lock = {
        "lock_version": 1,
        "package": compiled.name,
        "upstream": {
            "citation": f"{upstream_slug}@v1",
            "spec_sha256": compute_spec_sha256(target_upstream),
        },
        "core_abi": ABI_VERSION,
        "tier": compiled.tier,
        "compiled_spec_sha256": compute_spec_sha256(report.validated_spec),
        "health_contract_sha256": report.health_contract_sha256,
        "health_contract": report.health_contract,
    }
    spec_to_dir(
        final_spec,
        name=compiled.name,
        version=compiled.version,
        out_dir=target,
        context_yaml=compiled.context_yaml,
        lock_manifest=new_lock,
    )
    if isinstance(candidate_rules, list) and candidate_rules:
        (target / "rules.yaml").write_text(dump_rules_yaml(candidate_rules), encoding="utf-8")
    elif (target / "rules.yaml").is_file():
        (target / "rules.yaml").unlink()
    if preview.rebased_overrides and has_meaningful_overrides(preview.rebased_overrides):
        (target / "overrides.yaml").write_text(
            dump_overrides_yaml(preview.rebased_overrides),
            encoding="utf-8",
        )
    (target / "forkops.lock").write_text(yaml.safe_dump(new_lock, sort_keys=False), encoding="utf-8")
    meta_dir = target / ".forkops"
    meta_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (meta_dir / "upstream_base.yaml").write_text(
        yaml.safe_dump(dict(target_upstream), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    print(f"Applied upstream upgrade to {target} cleanly.", file=out)
    return 0
