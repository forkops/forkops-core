"""Agent Authoring & Lifecycle Harness (`describe_package`, `fork`, `patch`, `diff`, `publish`, editor).

All mutations enforce `require_writable(actor)`, execute full 4-Gate `compile_and_verify`
over live PostgreSQL `EXPLAIN` as `forkops_package_reader`, and persist immutable versions
or private owner drafts in `PackageStore`. Zero server-side LLM calls anywhere.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

import yaml

from forkops_core import ABI_VERSION
from forkops_core.db.reader import QueryError, Reader
from forkops_core.db.sql_query import CANONICAL_VIEWS
from forkops_core.mcp.executor import (
    allow_custom_view_js,
    json_safe,
    load_official_spec,
    resolve_package_record,
)
from forkops_core.packages.access import AccessDeniedError, require_writable, validate_package_title
from forkops_core.packages.compiler import classify_package_tier, compute_spec_sha256
from forkops_core.packages.errors import PackageError, VersionConflict, package_name
from forkops_core.packages.overrides import compute_spec_overrides
from forkops_core.packages.pulse_config import REVENUE_PULSE_CONFIG_SCHEMA
from forkops_core.packages.recipes import list_recipes, resolve_recipe
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES, get_base_engine
from forkops_core.packages.store import PackageStore
from forkops_core.packages.theme import validate_theme
from forkops_core.packages.verifier import compile_and_verify

AUTHORING_GUIDE_MD = f"""# ForkOps Core Authoring Guide (ABI v{ABI_VERSION})

## Golden Rules
1. **Zero business logic in view JS.** Compute every number in governed SQL (`queries`) or pure Python engines (`outputs`).
2. **Read-only ABI v{ABI_VERSION} views (`forkops_query.*`):**
   `{", ".join(sorted(CANONICAL_VIEWS))}`
   Use `v_goals` for all team, rep, and dimensional targets, and `v_deal_timeline` (`WHERE valid_during @> :as_of::timestamptz AND NOT is_deleted`, checking `basis` and `inspect_workspace.live_tracking_since`) for fast point-in-time historical queries across quarters. Never query `public.*` directly.
3. **Inspect before writing:** Call `inspect_workspace` to verify pipelines, fiscal calendar, and custom fields, then test SQL with `query_workspace`.
4. **Atomic patching:** Prefer `patch_package` with `expected_spec_digest` (`set_config`, `patch_block`, `flip_look`, `reorder_blocks`, `upsert_view`, `add_recipe`, `set_theme`) over rewriting entire specs.
5. **Official packages are immutable:** Patching an official package (e.g. `sales_analytics`) automatically forks into a workspace package or requires `fork_package` first.
6. **4-Gate Compile-Verify:** Every `fork_package`, `patch_package`, and `publish_package` runs Schema -> SQL AST & `EXPLAIN` (`forkops_package_reader`) -> View/CSP Lint -> Health Contract verification before saving.
7. **BYO-Token Workflows:** Workflows return governed outputs + prompt templates directly to the caller; ForkOps Core makes zero server-side LLM calls.
"""


def _spec_yaml(spec: Mapping[str, Any]) -> str:
    return yaml.safe_dump(json_safe(dict(spec)), sort_keys=False, allow_unicode=True)


def _auto_fork_slug(base_slug: str, store: PackageStore) -> str:
    existing = {r["package_name"] for r in store.list_packages(include_archived=True)}
    candidate = f"my_{base_slug}"
    if candidate not in existing and candidate not in OFFICIAL_PACKAGE_NAMES:
        return candidate
    for idx in range(2, 100):
        cand = f"my_{base_slug}_{idx}"
        if cand not in existing and cand not in OFFICIAL_PACKAGE_NAMES:
            return cand
    raise PackageError(f"Could not allocate an automatic fork slug for '{base_slug}'. Specify new_name.")


def describe_package(
    reader: Reader,
    *,
    package: str,
    version: str | None = None,
    draft: bool = False,
) -> dict[str, Any]:
    """Return the complete self-describing contract for any official or workspace package."""
    rec = resolve_package_record(reader, package, version=version, draft=draft)
    spec = rec["spec"]
    slug = rec["name"]
    extends_slug = (rec["extends"] or "").split("@", 1)[0]
    eng = get_base_engine(slug) or get_base_engine(extends_slug)

    config_schema: dict[str, Any] = {}
    outputs_schema: list[dict[str, Any]] = []
    steps_meta: dict[str, Any] = {}
    slots_meta: dict[str, Any] = {}
    if eng is not None:
        config_schema = deepcopy(eng.config_schema)
        outputs_schema = deepcopy(eng.outputs_schema)
        steps_meta = eng.step_metadata()
        slots_meta = eng.slot_metadata()
    elif slug == "sales_analytics" or extends_slug == "sales_analytics":
        config_schema = deepcopy(REVENUE_PULSE_CONFIG_SCHEMA)

    return json_safe(
        {
            "name": slug,
            "version": rec["version"],
            "citation": rec["citation"],
            "title": spec.get("title") or slug,
            "summary": spec.get("summary") or "",
            "when_to_use": spec.get("when_to_use") or "",
            "is_official": rec["is_official"],
            "is_draft": rec["is_draft"],
            "extends": rec["extends"],
            "tier": classify_package_tier(spec, has_engine_py=rec["is_official"]),
            "spec_digest": compute_spec_sha256(spec),
            "config": spec.get("config") or {},
            "config_schema": config_schema,
            "outputs_schema": outputs_schema,
            "steps": steps_meta,
            "slot_contracts": slots_meta,
            "rules": spec.get("rules") or [],
            "slots": spec.get("slots") or {},
            "params": spec.get("params") or [],
            "scenarios": spec.get("scenarios") or [],
            "views": [
                {
                    "id": v.get("id"),
                    "title": v.get("title"),
                    "mode": v.get("mode") or ("blocks" if isinstance(v.get("blocks"), list) else "sandbox"),
                    "hidden": bool(v.get("hidden")),
                    "block_count": len(v.get("blocks") or []) if isinstance(v.get("blocks"), list) else 0,
                }
                for v in (spec.get("views") or [])
                if isinstance(v, Mapping)
            ],
            "workflows": [
                {
                    "id": w.get("id"),
                    "title": w.get("title"),
                    "description": w.get("description") or "",
                    "output_format": w.get("output_format") or "brief",
                }
                for w in (spec.get("workflows") or [])
                if isinstance(w, Mapping)
            ],
            "queries": sorted((spec.get("queries") or {}).keys()),
            "recipes": list_recipes(),
        }
    )


def fork_package(
    writer: Reader,
    *,
    source_package: str,
    new_name: str,
    title: str | None = None,
    summary: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Fork an official or workspace package into a new versioned workspace package."""
    require_writable(writer.actor, action="fork packages")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to fork packages.")

    target_slug = package_name(new_name)
    if target_slug in OFFICIAL_PACKAGE_NAMES:
        raise PackageError(f"Cannot fork onto reserved official package name '{target_slug}'.")

    store = PackageStore(writer.conn, writer.team_id)
    if store.get_version(target_slug) is not None:
        raise PackageError(f"Workspace package '{target_slug}' already exists. Choose a distinct name.")

    src = resolve_package_record(writer, source_package)
    spec = deepcopy(src["spec"])
    resolved_title = validate_package_title(title) if title else f"{spec.get('title') or src['name']} Fork"
    spec["title"] = resolved_title
    if summary is not None:
        spec["summary"] = str(summary).strip()
    if src["is_official"]:
        spec["extends"] = src["citation"]
        spec["parent"] = src["citation"]
    else:
        spec["parent"] = src["citation"]

    report = compile_and_verify(spec, reader=writer)
    if not report.ok or report.validated_spec is None:
        reasons = "; ".join(d.message for d in report.diagnostics)
        raise PackageError(f"4-Gate verification failed: {reasons}")

    base_spec_for_ov = src["spec"] if src["is_official"] else None
    sparse_overrides = compute_spec_overrides(base_spec_for_ov, report.validated_spec) if base_spec_for_ov is not None else None
    saved = store.save_version(
        name=target_slug,
        definition=report.validated_spec,
        definition_yaml=_spec_yaml(report.validated_spec),
        health_contract=report.health_contract,
        lock_manifest={
            "lock_version": 1,
            "package": target_slug,
            "upstream": {"citation": src["citation"]},
            "core_abi": ABI_VERSION,
            "tier": classify_package_tier(report.validated_spec),
            "compiled_spec_sha256": compute_spec_sha256(report.validated_spec),
            "health_contract_sha256": report.health_contract_sha256,
        },
        overrides=sparse_overrides,
        note=note or f"Forked from {src['citation']}",
        created_by=writer.actor.actor_email or "owner",
        display_title=resolved_title,
    )
    return json_safe(
        {
            "ok": True,
            "package": target_slug,
            "version": saved["version"],
            "citation": saved["citation"],
            "title": saved["title"],
            "extends": report.validated_spec.get("extends"),
            "spec_digest": compute_spec_sha256(report.validated_spec),
            "health_contract_sha256": report.health_contract_sha256,
        }
    )


def _apply_patch_op(spec: dict[str, Any], op: Mapping[str, Any]) -> str:
    kind = str(op.get("op") or "").strip()
    if not kind:
        raise PackageError("Each patch operation requires an 'op' field.")

    if kind == "set_config":
        patch = op.get("config") or op.get("patch")
        if not isinstance(patch, Mapping):
            raise PackageError("set_config requires a 'config' or 'patch' object.")
        cfg = dict(spec.get("config") or {})
        for k, v in patch.items():
            if isinstance(v, Mapping) and isinstance(cfg.get(k), Mapping):
                cfg[k] = {**cfg[k], **v}
            else:
                cfg[k] = deepcopy(v)
        spec["config"] = cfg
        return "Updated package config"

    if kind == "set_theme":
        th = validate_theme(op.get("theme"))
        spec["theme"] = th or {}
        return "Updated theme"

    if kind == "set_scenarios":
        sc = op.get("scenarios")
        if not isinstance(sc, list):
            raise PackageError("set_scenarios requires a list of scenarios.")
        spec["scenarios"] = deepcopy(sc)
        return f"Updated {len(sc)} scenario(s)"

    if kind == "upsert_query":
        qname = str(op.get("name") or "").strip()
        qsql = str(op.get("sql") or "").strip()
        if not qname or not qsql:
            raise PackageError("upsert_query requires non-empty 'name' and 'sql'.")
        queries = dict(spec.get("queries") or {})
        qdef: dict[str, Any] = {"sql": qsql}
        if isinstance(op.get("defaults"), Mapping):
            qdef["defaults"] = deepcopy(dict(op["defaults"]))
        queries[qname] = qdef
        spec["queries"] = queries
        return f"Upserted query '{qname}'"

    if kind == "delete_query":
        qname = str(op.get("name") or "").strip()
        queries = dict(spec.get("queries") or {})
        queries.pop(qname, None)
        spec["queries"] = queries
        return f"Deleted query '{qname}'"

    if kind == "upsert_view":
        view = op.get("view")
        if not isinstance(view, Mapping) or not view.get("id"):
            raise PackageError("upsert_view requires a 'view' object with an 'id'.")
        views = [dict(v) for v in (spec.get("views") or [])]
        vid = str(view["id"])
        replaced = False
        for idx, existing in enumerate(views):
            if existing.get("id") == vid:
                views[idx] = deepcopy(dict(view))
                replaced = True
                break
        if not replaced:
            insert_idx = op.get("index")
            if isinstance(insert_idx, int) and 0 <= insert_idx <= len(views):
                views.insert(insert_idx, deepcopy(dict(view)))
            else:
                views.append(deepcopy(dict(view)))
        spec["views"] = views
        return f"{'Updated' if replaced else 'Added'} view '{vid}'"

    if kind == "delete_view":
        vid = str(op.get("view_id") or op.get("id") or "").strip()
        views = [v for v in (spec.get("views") or []) if v.get("id") != vid]
        if not views and not spec.get("extends"):
            raise PackageError("Cannot delete the last remaining view of a standalone package.")
        spec["views"] = views
        return f"Removed view '{vid}'"

    if kind == "rename_view":
        vid = str(op.get("view_id") or "").strip()
        title = str(op.get("title") or "").strip()
        if not vid or not title:
            raise PackageError("rename_view requires 'view_id' and non-empty 'title'.")
        for v in spec.get("views") or []:
            if v.get("id") == vid:
                v["title"] = title
                return f"Renamed view '{vid}' to '{title}'"
        raise PackageError(f"View '{vid}' not found.")

    if kind == "patch_block":
        vid = str(op.get("view_id") or "").strip()
        bid = str(op.get("block_id") or "").strip()
        patch = op.get("patch")
        if not vid or not bid or not isinstance(patch, Mapping):
            raise PackageError("patch_block requires 'view_id', 'block_id', and 'patch'.")
        for v in spec.get("views") or []:
            if v.get("id") == vid and isinstance(v.get("blocks"), list):
                for idx, blk in enumerate(v["blocks"]):
                    if isinstance(blk, Mapping) and blk.get("id") == bid:
                        updated = dict(blk)
                        for pk, pv in patch.items():
                            if pv is None:
                                updated.pop(pk, None)
                            else:
                                updated[pk] = deepcopy(pv)
                        v["blocks"][idx] = updated
                        return f"Patched block '{bid}' in '{vid}'"
        raise PackageError(f"Block '{bid}' not found in view '{vid}'.")

    if kind == "flip_look":
        vid = str(op.get("view_id") or "").strip()
        bid = str(op.get("block_id") or "").strip()
        new_kind = str(op.get("kind") or "").strip()
        if not vid or not bid or not new_kind:
            raise PackageError("flip_look requires 'view_id', 'block_id', and 'kind'.")
        return _apply_patch_op(
            spec,
            {
                "op": "patch_block",
                "view_id": vid,
                "block_id": bid,
                "patch": {"kind": new_kind, **(dict(op.get("patch") or {}))},
            },
        )

    if kind == "reorder_blocks":
        vid = str(op.get("view_id") or "").strip()
        order = op.get("order")
        if not vid or not isinstance(order, list):
            raise PackageError("reorder_blocks requires 'view_id' and 'order' list.")
        for v in spec.get("views") or []:
            if v.get("id") == vid and isinstance(v.get("blocks"), list):
                by_id = {b["id"]: b for b in v["blocks"] if isinstance(b, Mapping) and b.get("id")}
                reordered = [by_id[bid] for bid in order if bid in by_id]
                remainder = [b for b in v["blocks"] if b.get("id") not in set(order)]
                v["blocks"] = reordered + remainder
                return f"Reordered blocks in '{vid}'"
        raise PackageError(f"View '{vid}' not found.")

    if kind == "add_recipe":
        vid = str(op.get("view_id") or "").strip()
        recipe_id = str(op.get("recipe_id") or "").strip()
        if not vid or not recipe_id:
            raise PackageError("add_recipe requires 'view_id' and 'recipe_id'.")
        resolved = resolve_recipe(
            recipe_id,
            block_id=op.get("block_id"),
            title=op.get("title"),
            subtitle=op.get("subtitle"),
            span=op.get("span"),
            overrides=op.get("overrides"),
        )
        target_v = next((v for v in (spec.get("views") or []) if v.get("id") == vid), None)
        if target_v is None:
            raise PackageError(f"Target view '{vid}' does not exist; add it with upsert_view first.")
        if resolved.get("query_name") and resolved.get("query_sql"):
            queries = dict(spec.get("queries") or {})
            queries.setdefault(str(resolved["query_name"]), {"sql": str(resolved["query_sql"])})
            spec["queries"] = queries
        blocks = list(target_v.get("blocks") or [])
        blocks.append(deepcopy(resolved["block"]))
        target_v["blocks"] = blocks
        return f"Added recipe '{recipe_id}' to '{vid}'"

    if kind == "upsert_workflow":
        wf = op.get("workflow")
        if not isinstance(wf, Mapping) or not wf.get("id"):
            raise PackageError("upsert_workflow requires a 'workflow' object with an 'id'.")
        wfs = [dict(w) for w in (spec.get("workflows") or [])]
        wid = str(wf["id"])
        for idx, existing in enumerate(wfs):
            if existing.get("id") == wid:
                wfs[idx] = deepcopy(dict(wf))
                spec["workflows"] = wfs
                return f"Updated workflow '{wid}'"
        wfs.append(deepcopy(dict(wf)))
        spec["workflows"] = wfs
        return f"Added workflow '{wid}'"

    if kind == "delete_workflow":
        wid = str(op.get("workflow_id") or op.get("id") or "").strip()
        spec["workflows"] = [w for w in (spec.get("workflows") or []) if w.get("id") != wid]
        return f"Removed workflow '{wid}'"

    if kind == "set_rules":
        raw_r = op.get("rules")
        if raw_r is None:
            spec.pop("rules", None)
            return "Cleared declarative rules"
        if not isinstance(raw_r, list):
            raise PackageError("set_rules requires a 'rules' list or null.")
        spec["rules"] = deepcopy(raw_r)
        return f"Updated {len(raw_r)} declarative rule(s)"

    if kind == "upsert_rule":
        rule = op.get("rule")
        if not isinstance(rule, Mapping) or not rule.get("id"):
            raise PackageError("upsert_rule requires a 'rule' object with an 'id'.")
        rid = str(rule["id"])
        existing = [dict(r) for r in (spec.get("rules") or [])]
        for idx, item in enumerate(existing):
            if item.get("id") == rid:
                existing[idx] = deepcopy(dict(rule))
                spec["rules"] = existing
                return f"Updated rule '{rid}'"
        existing.append(deepcopy(dict(rule)))
        spec["rules"] = existing
        return f"Added rule '{rid}'"

    if kind == "remove_rule":
        rid = str(op.get("rule_id") or op.get("id") or "").strip()
        remaining = [r for r in (spec.get("rules") or []) if r.get("id") != rid]
        if remaining:
            spec["rules"] = remaining
        else:
            spec.pop("rules", None)
        return f"Removed rule '{rid}'"

    if kind == "set_slots":
        raw_s = op.get("slots")
        if raw_s is None:
            spec.pop("slots", None)
            return "Cleared SQL slot bindings"
        if not isinstance(raw_s, Mapping):
            raise PackageError("set_slots requires a 'slots' mapping or null.")
        cur = {} if op.get("replace") else dict(spec.get("slots") or {})
        for sk, sv in raw_s.items():
            if sv is None:
                cur.pop(sk, None)
            else:
                cur[sk] = sv
        if cur:
            spec["slots"] = cur
        else:
            spec.pop("slots", None)
        return f"Updated SQL slot bindings ({', '.join(sorted(cur)) or 'none'})"

    raise PackageError(f"Unsupported patch op: '{kind}'.")


def patch_package(
    writer: Reader,
    *,
    package: str,
    ops: Sequence[Mapping[str, Any]],
    expected_spec_digest: str | None = None,
    publish: bool = False,
    note: str | None = None,
    auto_fork_name: str | None = None,
) -> dict[str, Any]:
    """Apply atomic structured ops, run 4-Gate Verify, and save Draft or publish immutable `vN+1`."""
    require_writable(writer.actor, action="patch packages")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to patch packages.")
    if not ops:
        raise PackageError("At least one patch operation is required.")

    store = PackageStore(writer.conn, writer.team_id)
    actor_key = writer.actor.actor_email or str(writer.actor.actor_user_id or "owner")
    slug = package_name(package)
    auto_forked = False

    if slug in OFFICIAL_PACKAGE_NAMES:
        base_spec = load_official_spec(slug)
        base_citation = f"{slug}@v1"
        if expected_spec_digest and compute_spec_sha256(base_spec) != expected_spec_digest:
            raise VersionConflict("Package digest mismatch; call describe_package to refresh spec_digest.")
        target_slug = package_name(auto_fork_name) if auto_fork_name else _auto_fork_slug(slug, store)
        working = deepcopy(base_spec)
        working["extends"] = base_citation
        working["parent"] = base_citation
        working["title"] = f"My {base_spec.get('title') or slug}"
        auto_forked = True
        base_version = "v1"
    else:
        target_slug = slug
        draft_row = store.get_draft(target_slug, updated_by=actor_key)
        active_row = store.get_version(target_slug)
        if draft_row is not None:
            working = deepcopy(dict(draft_row["definition"]))
            base_version = str(draft_row.get("base_version") or (active_row or {}).get("version") or "v1")
        elif active_row is not None:
            working = deepcopy(dict(active_row["definition"]))
            base_version = str(active_row["version"])
        else:
            raise PackageError(f"Workspace package '{target_slug}' not found.")
        if expected_spec_digest and compute_spec_sha256(working) != expected_spec_digest:
            raise VersionConflict("Package digest mismatch; call describe_package to refresh spec_digest.")

    original_before_patch = deepcopy(working)
    summaries = [_apply_patch_op(working, op) for op in ops]
    report = compile_and_verify(working, reader=writer)
    if not report.ok or report.validated_spec is None:
        reasons = "; ".join(d.message for d in report.diagnostics)
        raise PackageError(f"4-Gate verification failed: {reasons}")

    validated = report.validated_spec
    if not allow_custom_view_js():
        js_changes = inspect_high_impact_spec_changes(original_before_patch, validated)
        if js_changes.get("has_custom_js_changes"):
            raise PackageError(
                "Custom view JavaScript is disabled on this server "
                "(set FORKOPS_ALLOW_CUSTOM_VIEW_JS=true to enable). "
                "Use declarative blocks or editorial views instead."
            )
    digest = compute_spec_sha256(validated)
    edit_summary = "; ".join(summaries)

    if publish:
        saved = store.save_version(
            name=target_slug,
            definition=validated,
            definition_yaml=_spec_yaml(validated),
            health_contract=report.health_contract,
            lock_manifest={
                "lock_version": 1,
                "package": target_slug,
                "upstream": {"citation": validated.get("extends") or validated.get("parent")},
                "core_abi": ABI_VERSION,
                "tier": classify_package_tier(validated),
                "compiled_spec_sha256": digest,
                "health_contract_sha256": report.health_contract_sha256,
            },
            note=note or edit_summary,
            created_by=actor_key,
            display_title=str(validated.get("title") or target_slug),
        )
        store.discard_draft(target_slug, updated_by=actor_key)
        return json_safe(
            {
                "ok": True,
                "saved": True,
                "saved_to": "published",
                "auto_forked": auto_forked,
                "package": target_slug,
                "version": saved["version"],
                "citation": saved["citation"],
                "has_draft": False,
                "edit_summary": edit_summary,
                "spec_digest": digest,
                "health_contract_sha256": report.health_contract_sha256,
            }
        )

    store.save_draft(
        name=target_slug,
        updated_by=actor_key,
        definition=validated,
        definition_yaml=_spec_yaml(validated),
        base_version=base_version,
        lock_manifest={
            "lock_version": 1,
            "package": target_slug,
            "core_abi": ABI_VERSION,
            "tier": classify_package_tier(validated),
            "compiled_spec_sha256": digest,
            "health_contract_sha256": report.health_contract_sha256,
        },
    )
    return json_safe(
        {
            "ok": True,
            "saved": True,
            "saved_to": "draft",
            "auto_forked": auto_forked,
            "package": target_slug,
            "base_version": base_version,
            "has_draft": True,
            "edit_summary": edit_summary,
            "spec_digest": digest,
            "health_contract_sha256": report.health_contract_sha256,
        }
    )


def _extract_custom_js_map(spec: Mapping[str, Any] | None) -> dict[str, str]:
    """Return mapping of view_id (or view_id#block_id) -> non-empty JS code."""
    js_map: dict[str, str] = {}
    for v in (spec or {}).get("views") or ():
        if not isinstance(v, Mapping) or not v.get("id"):
            continue
        vid = str(v["id"])
        raw_js = str(v.get("js") or "").strip()
        if raw_js:
            js_map[vid] = raw_js
        for blk in v.get("blocks") or ():
            if isinstance(blk, Mapping) and blk.get("kind") == "custom_sandbox":
                bjs = str(blk.get("js") or "").strip()
                if bjs:
                    bid = str(blk.get("id") or "custom_sandbox")
                    js_map[f"{vid}#{bid}"] = bjs
    return js_map


def _unified_text_diff(before: str, after: str, *, fromfile: str, tofile: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=fromfile,
            tofile=tofile,
            n=2,
        )
    )


def build_workflow_prompt_diffs(
    before_spec: Mapping[str, Any] | None,
    after_spec: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Build explicit per-workflow prompt diffs for review before publish (F-03)."""
    before_wfs = {
        str(w["id"]): w
        for w in ((before_spec or {}).get("workflows") or ())
        if isinstance(w, Mapping) and w.get("id")
    }
    after_wfs = {
        str(w["id"]): w
        for w in (after_spec.get("workflows") or ())
        if isinstance(w, Mapping) and w.get("id")
    }
    diffs: list[dict[str, Any]] = []
    for wid in sorted(set(before_wfs) | set(after_wfs)):
        bw = before_wfs.get(wid)
        aw = after_wfs.get(wid)
        before_prompt = str((bw or {}).get("prompt_template") or (bw or {}).get("prompt") or "")
        after_prompt = str((aw or {}).get("prompt_template") or (aw or {}).get("prompt") or "")
        if bw is None:
            change_type = "added"
        elif aw is None:
            change_type = "removed"
        elif before_prompt != after_prompt or bw != aw:
            change_type = "modified"
        else:
            continue
        diffs.append(
            {
                "id": wid,
                "change_type": change_type,
                "before_prompt": before_prompt,
                "after_prompt": after_prompt,
                "unified_diff": _unified_text_diff(
                    before_prompt,
                    after_prompt,
                    fromfile=f"before/workflows/{wid}.md",
                    tofile=f"after/workflows/{wid}.md",
                ),
            }
        )
    return diffs


def build_custom_view_js_diffs(
    before_spec: Mapping[str, Any] | None,
    after_spec: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Build explicit per-view / custom_sandbox block JS diffs (F-03/F-04)."""
    before_js = _extract_custom_js_map(before_spec)
    after_js = _extract_custom_js_map(after_spec)
    diffs: list[dict[str, Any]] = []
    for target in sorted(set(before_js) | set(after_js)):
        b_code = before_js.get(target, "")
        a_code = after_js.get(target, "")
        if b_code == a_code:
            continue
        change_type = "added" if not b_code else ("removed" if not a_code else "modified")
        diffs.append(
            {
                "target": target,
                "change_type": change_type,
                "before_js": b_code,
                "after_js": a_code,
                "unified_diff": _unified_text_diff(
                    b_code,
                    a_code,
                    fromfile=f"before/views/{target}.js",
                    tofile=f"after/views/{target}.js",
                ),
            }
        )
    return diffs


def ops_contain_high_impact_changes(ops: Sequence[Mapping[str, Any]] | None) -> bool:
    """Return True if any patch op introduces or modifies workflow prompts or custom view JS."""
    for op in ops or ():
        if not isinstance(op, Mapping):
            continue
        if str(op.get("op") or "").strip().lower() == "upsert_workflow":
            return True
        if str(op.get("js") or "").strip():
            return True
        view_obj = op.get("view")
        if isinstance(view_obj, Mapping):
            if str(view_obj.get("js") or "").strip():
                return True
            if any(
                isinstance(b, Mapping) and str(b.get("js") or "").strip()
                for b in (view_obj.get("blocks") or ())
            ):
                return True
        blk_obj = op.get("block")
        if isinstance(blk_obj, Mapping) and str(blk_obj.get("js") or "").strip():
            return True
        patch_obj = op.get("patch")
        if isinstance(patch_obj, Mapping) and str(patch_obj.get("js") or "").strip():
            return True
    return False


def inspect_high_impact_spec_changes(
    before_spec: Mapping[str, Any] | None,
    after_spec: Mapping[str, Any],
) -> dict[str, Any]:
    """Identify workflow prompt changes and non-empty custom view JS changes between specs (F-02/F-03)."""
    before_wfs = {
        str(w.get("id") or ""): w
        for w in ((before_spec or {}).get("workflows") or ())
        if isinstance(w, Mapping) and w.get("id")
    }
    changed_workflows: list[str] = []
    for wf in after_spec.get("workflows") or ():
        if not isinstance(wf, Mapping) or not wf.get("id"):
            continue
        wid = str(wf["id"])
        if before_wfs.get(wid) != wf:
            changed_workflows.append(wid)

    before_js = _extract_custom_js_map(before_spec)
    after_js = _extract_custom_js_map(after_spec)
    changed_custom_js_views: list[str] = [
        target for target, js_code in sorted(after_js.items()) if js_code and js_code != before_js.get(target, "")
    ]

    return {
        "has_workflow_prompt_changes": bool(changed_workflows),
        "changed_workflows": changed_workflows,
        "has_custom_js_changes": bool(changed_custom_js_views),
        "changed_custom_js_views": changed_custom_js_views,
        "requires_confirmation": bool(changed_workflows or changed_custom_js_views),
    }


def inspect_draft_high_impact_changes(reader: Reader, *, package: str) -> dict[str, Any]:
    """Inspect a caller's pending draft for workflow prompt or custom view JS additions/changes."""
    if getattr(reader, "conn", None) is None:
        return {
            "has_workflow_prompt_changes": False,
            "changed_workflows": [],
            "has_custom_js_changes": False,
            "changed_custom_js_views": [],
            "requires_confirmation": False,
            "draft_spec_digest": None,
        }
    slug = package_name(package)
    store = PackageStore(reader.conn, reader.team_id)
    actor_key = reader.actor.actor_email or str(reader.actor.actor_user_id or "owner")
    draft_row = store.get_draft(slug, updated_by=actor_key)
    if draft_row is None:
        return {
            "has_workflow_prompt_changes": False,
            "changed_workflows": [],
            "has_custom_js_changes": False,
            "changed_custom_js_views": [],
            "requires_confirmation": False,
            "draft_spec_digest": None,
        }
    draft_spec = dict(draft_row["definition"])
    active_row = store.get_version(slug)
    active_spec = dict(active_row["definition"]) if active_row is not None else None
    info = inspect_high_impact_spec_changes(active_spec, draft_spec)
    info["draft_spec_digest"] = compute_spec_sha256(draft_spec)
    return info


def diff_package(
    reader: Reader,
    *,
    package: str,
    from_version: str | None = None,
    to_version: str | None = None,
    draft: bool = True,
) -> dict[str, Any]:
    """Compute a structural diff between active published version and Draft (or two versions)."""
    if getattr(reader, "conn", None) is None:
        raise QueryError("PostgreSQL connection is required to diff workspace package versions.")
    slug = package_name(package)
    store = PackageStore(reader.conn, reader.team_id)

    base_row = store.get_version(slug, from_version)
    if base_row is None:
        raise PackageError(f"Package '{slug}' base version not found.")
    left = dict(base_row["definition"])
    left_label = f"{slug}@{base_row['version']}"

    if to_version is not None:
        right_row = store.get_version(slug, to_version)
        if right_row is None:
            raise PackageError(f"Package '{slug}@{to_version}' not found.")
        right = dict(right_row["definition"])
        right_label = f"{slug}@{right_row['version']}"
    elif draft:
        actor_key = reader.actor.actor_email or str(reader.actor.actor_user_id or "owner")
        draft_row = store.get_draft(slug, updated_by=actor_key)
        if draft_row is None:
            return {
                "package": slug,
                "from": left_label,
                "to": left_label,
                "changed": False,
                "summary": "No pending draft.",
                "changes": [],
            }
        right = dict(draft_row["definition"])
        right_label = f"{slug}@draft"
    else:
        raise PackageError("Specify to_version or draft=True.")

    changes: list[dict[str, Any]] = []
    for section in ("title", "summary", "config", "theme", "queries", "views", "workflows", "scenarios", "params"):
        lv = left.get(section)
        rv = right.get(section)
        if lv != rv:
            changes.append({"section": section, "before": lv, "after": rv})

    workflow_prompt_diffs = build_workflow_prompt_diffs(left, right)
    custom_view_js_diffs = build_custom_view_js_diffs(left, right)
    high_impact_changes = inspect_high_impact_spec_changes(left, right)

    return json_safe(
        {
            "package": slug,
            "from": left_label,
            "to": right_label,
            "changed": bool(changes),
            "summary": f"{len(changes)} section(s) changed: {', '.join(c['section'] for c in changes)}" if changes else "No differences.",
            "changes": changes,
            "workflow_prompt_diffs": workflow_prompt_diffs,
            "custom_view_js_diffs": custom_view_js_diffs,
            "high_impact_changes": high_impact_changes,
        }
    )


def publish_package(writer: Reader, *, package: str, note: str | None = None) -> dict[str, Any]:
    """Promote the caller's pending Draft to an immutable published `vN+1` version."""
    require_writable(writer.actor, action="publish packages")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to publish packages.")
    slug = package_name(package)
    store = PackageStore(writer.conn, writer.team_id)
    actor_key = writer.actor.actor_email or str(writer.actor.actor_user_id or "owner")
    draft_row = store.get_draft(slug, updated_by=actor_key)
    if draft_row is None:
        raise PackageError(f"No pending draft to publish for '{slug}'.")

    report = compile_and_verify(dict(draft_row["definition"]), reader=writer)
    if not report.ok or report.validated_spec is None:
        reasons = "; ".join(d.message for d in report.diagnostics)
        raise PackageError(f"Draft failed 4-Gate verification: {reasons}")

    saved = store.save_version(
        name=slug,
        definition=report.validated_spec,
        definition_yaml=_spec_yaml(report.validated_spec),
        health_contract=report.health_contract,
        lock_manifest=dict(draft_row.get("lock_manifest") or {}),
        note=note or "Published draft",
        created_by=actor_key,
        display_title=str(report.validated_spec.get("title") or slug),
    )
    store.discard_draft(slug, updated_by=actor_key)
    return json_safe(
        {
            "ok": True,
            "package": slug,
            "version": saved["version"],
            "citation": saved["citation"],
            "has_draft": False,
            "spec_digest": compute_spec_sha256(report.validated_spec),
        }
    )


def discard_draft(writer: Reader, *, package: str) -> dict[str, Any]:
    """Discard the caller's pending private draft."""
    require_writable(writer.actor, action="discard drafts")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to discard drafts.")
    slug = package_name(package)
    store = PackageStore(writer.conn, writer.team_id)
    actor_key = writer.actor.actor_email or str(writer.actor.actor_user_id or "owner")
    discarded = store.discard_draft(slug, updated_by=actor_key)
    return {"ok": True, "package": slug, "discarded": discarded, "has_draft": False}


def set_package_version(writer: Reader, *, package: str, version: str) -> dict[str, Any]:
    """Switch active pointer for a workspace package to an existing immutable version (rollback/pin)."""
    require_writable(writer.actor, action="switch package versions")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to switch package versions.")
    slug = package_name(package)
    store = PackageStore(writer.conn, writer.team_id)
    res = store.set_active_version(slug, version.strip(), actor_email=writer.actor.actor_email)
    return {"ok": True, **res, "citation": f"{slug}@{res['active_version']}"}


def rename_package(writer: Reader, *, package: str, title: str) -> dict[str, Any]:
    """Rename a workspace package's display title."""
    require_writable(writer.actor, action="rename packages")
    if writer.conn is None:
        raise QueryError("PostgreSQL connection is required to rename packages.")
    slug = package_name(package)
    if slug in OFFICIAL_PACKAGE_NAMES:
        raise PackageError("Official packages cannot be renamed; fork the package first.")
    clean = validate_package_title(title)
    store = PackageStore(writer.conn, writer.team_id)
    if store.get_version(slug) is None:
        raise PackageError(f"Workspace package '{slug}' not found.")
    writer.conn.execute(
        """
        UPDATE public.workspace_package_active
        SET display_title = %s, updated_at = now()
        WHERE team_id = %s AND package_name = %s
        """,
        (clean, writer.team_id, slug),
    )
    store.audit(slug, "rename_package", actor_email=writer.actor.actor_email, details={"title": clean})
    return {"ok": True, "package": slug, "title": clean}


def customize_package(
    writer: Reader,
    *,
    package: str | None = None,
    preset: str | None = None,
    colors: Mapping[str, str] | None = None,
    brand_name: str | None = None,
    subtitle: str | None = None,
    logo_data_uri: str | None = None,
) -> dict[str, Any]:
    """Update branding/theme on a workspace fork (auto-forking `sales_analytics` if omitted)."""
    target = package or "sales_analytics"
    theme_payload: dict[str, Any] = {}
    if preset is not None:
        theme_payload["preset"] = preset
    if colors is not None:
        theme_payload["colors"] = dict(colors)
    if brand_name is not None:
        theme_payload["brand_name"] = brand_name
    if subtitle is not None:
        theme_payload["subtitle"] = subtitle
    if logo_data_uri is not None:
        theme_payload["logo_data_uri"] = logo_data_uri
    validated_theme = validate_theme(theme_payload) or {}
    return patch_package(
        writer,
        package=target,
        ops=[{"op": "set_theme", "theme": validated_theme}],
        publish=True,
        note="Customized package branding & theme",
    )


_ALLOWED_LAYOUT_CHANGE_KEYS: frozenset[str] = frozenset({
    "hidden",
    "span",
    "display",
    "title",
    "subtitle",
    "order",
    "collapsed",
    "width",
})


def update_package_layout(
    writer: Reader,
    *,
    package: str,
    changes: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Apply UI layout mutations (hide/show/span/display) deterministically via `patch_package`."""
    ops: list[dict[str, Any]] = []
    for ch in changes:
        vid = str(ch.get("view_id") or "overview")
        bid = str(ch.get("block_id") or ch.get("metric") or "")
        if not bid:
            continue
        raw_patch = {k: v for k, v in ch.items() if k not in {"view_id", "block_id", "metric"}}
        disallowed = sorted(set(raw_patch.keys()) - _ALLOWED_LAYOUT_CHANGE_KEYS)
        if disallowed:
            raise PackageError(
                f"update_package_layout only supports layout keys ({', '.join(sorted(_ALLOWED_LAYOUT_CHANGE_KEYS))}); "
                f"rejected: {', '.join(disallowed)}."
            )
        ops.append({"op": "patch_block", "view_id": vid, "block_id": bid, "patch": raw_patch})
    if not ops:
        raise PackageError("No valid layout changes supplied.")
    return patch_package(writer, package=package, ops=ops, publish=True, note="Updated layout")


def get_package_editor_state(
    reader: Reader,
    *,
    package: str,
    view: str | None = None,
) -> dict[str, Any]:
    """Return compact structured state for the zero-LLM owner Edit Mode inspector."""
    if reader.actor_role != "owner" or reader.actor.is_demo:
        raise AccessDeniedError("Edit mode is available only to owners in writable workspaces.")
    desc = describe_package(reader, package=package)
    rec = resolve_package_record(reader, package)
    spec = rec["spec"]
    views = list(spec.get("views") or [])
    active_view = view or (str(views[0]["id"]) if views else "overview")
    has_draft = False
    if not rec["is_official"] and getattr(reader, "conn", None) is not None:
        store = PackageStore(reader.conn, reader.team_id)
        actor_key = reader.actor.actor_email or str(reader.actor.actor_user_id or "owner")
        has_draft = store.get_draft(rec["name"], updated_by=actor_key) is not None

    return json_safe(
        {
            "package": {
                "name": rec["name"],
                "title": desc["title"],
                "version": rec["version"],
                "active_version": rec.get("active_version", rec["version"]),
                "has_draft": has_draft,
                "is_official": rec["is_official"],
                "is_shared": False,
                "extends": rec["extends"],
            },
            "active_view": active_view,
            "views": views,
            "config": desc["config"],
            "config_overrides": {},
            "config_schema": desc["config_schema"],
            "recipes": desc["recipes"],
            "spec_digest": desc["spec_digest"],
        }
    )
