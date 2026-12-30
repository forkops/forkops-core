"""Lossless bidirectional Git directory <-> PackageV2 DB compiler.

Every official, community, or customer-forked package shares ONE canonical on-disk layout:

    <package-slug>/
    ├── forkops.yaml          # Manifest (schema_version, name, version, extends, params, outputs, scenarios, theme)
    ├── forkops.lock          # Provenance (upstream citation/repo/sha, core_abi, tier, compiled_spec_sha256, health_contract)
    ├── config.yaml           # Business assumptions (pacing curves, exclusions, thresholds, SQL hooks)
    ├── context.yaml          # Domain methodology, cannot_compute rules, reading guidance
    ├── queries/*.sql         # Parameterized read-only Postgres SQL over forkops_query.v_*
    ├── views/*.yaml          # Composable Tier-1 blocks / Tier-1.5 editorial / Tier-2 sandbox views
    ├── views/sandbox/<id>/   # Companion index.html, style.css, script.js for sandbox/editorial views
    ├── workflows/*.md        # YAML frontmatter + Markdown prompt body
    ├── engine/*.py           # OPTIONAL (Tier L3): pure Python compute engine (self-hosted in H1)
    ├── tests/                # Deterministic golden fixtures & expected Decimal tests
    └── AGENT.md              # Package-specific authoring guidance + opt-in feedback skill

Round-trip invariant enforced by Conformance Suite:
    normalize_spec(dir_to_spec(spec_to_dir(spec))) == normalize_spec(spec)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from forkops_core import ABI_VERSION
from forkops_core.packages.errors import CompileError, PackageError
from forkops_core.packages.rules import dump_rules_yaml, load_rules_yaml
from forkops_core.packages.schema import QUERY_NAME_RE, VIEW_ID_RE, validate_spec

PackageTier = Literal["L1", "L2", "L3"]

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)\Z", re.DOTALL)
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}\Z", re.ASCII)
_PACKAGE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,127}\Z", re.ASCII)


class _UniqueSafeLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise CompileError(f"YAML keys must be unique strings (duplicate key: {key!r})")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        parsed = yaml.load(text, Loader=_UniqueSafeLoader)
    except yaml.YAMLError as exc:
        raise CompileError(f"Invalid YAML in {path.name}: {exc}") from None
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise CompileError(f"Expected a YAML mapping in {path.name}")
    return parsed


def _dump_yaml(data: Mapping[str, Any]) -> str:
    return yaml.safe_dump(dict(data), sort_keys=False, allow_unicode=True, width=100)


def _assert_inside_root(root: Path, candidate: Path) -> Path:
    resolved_root = root.resolve()
    resolved = candidate.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise CompileError(f"Path escapes package root: {candidate}")
    return resolved


def compute_spec_sha256(spec: Mapping[str, Any]) -> str:
    canonical = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def classify_package_tier(spec: Mapping[str, Any], *, has_engine_py: bool = False) -> PackageTier:
    """Deterministically classify a package into L1 (Config), L2 (Governed SQL/Views/Workflows), or L3 (Python)."""
    if has_engine_py:
        return "L3"
    has_l2 = (
        bool(spec.get("queries"))
        or bool(spec.get("slots"))
        or bool(spec.get("views"))
        or bool(spec.get("workflows"))
    )
    if not has_l2:
        cfg = spec.get("config")
        if isinstance(cfg, Mapping):
            # Check for SQL slot or legacy Layer-3 SQL compute hook references in config
            if cfg.get("slots") or cfg.get("deal_filter_query") or cfg.get("custom_play_queries"):
                has_l2 = True
            scope_cfg = cfg.get("scope")
            if isinstance(scope_cfg, Mapping) and scope_cfg.get("deal_filter_query"):
                has_l2 = True
            pacing_cfg = cfg.get("pacing")
            if isinstance(pacing_cfg, Mapping):
                curve = pacing_cfg.get("curve")
                if isinstance(curve, Mapping) and curve.get("type") == "sql_query":
                    has_l2 = True
            cov_cfg = cfg.get("coverage")
            if isinstance(cov_cfg, Mapping) and cov_cfg.get("stage_weights_query"):
                has_l2 = True
    return "L2" if has_l2 else "L1"


def assert_cloud_push_allowed(compiled: CompiledPackage) -> None:
    """Fail closed with actionable H1 guidance if a user attempts to push a Tier-L3 Python package to Cloud."""
    if compiled.tier == "L3":
        raise CompileError(
            f"Package '{compiled.name}' includes custom Python compute (`engine/*.py` — Tier L3). "
            "In H1, L3 packages run self-hosted (`forkops test` / `forkops up`). "
            "To deploy on ForkOps Cloud, move custom logic into governed SQL hooks "
            "(`queries/*.sql`, `deal_filter_query`, `custom_play_queries`) or run self-hosted."
        )


@dataclass(frozen=True)
class CompiledPackage:
    name: str
    version: str
    tier: PackageTier
    spec: dict[str, Any]
    definition_yaml: str
    context_yaml: str | None
    lock_manifest: dict[str, Any]
    compiled_spec_sha256: str
    engine_files: tuple[str, ...] = ()
    requires: dict[str, Any] = field(default_factory=dict)


def _parse_workflow_markdown(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise CompileError(f"Workflow {path.name} must begin with YAML frontmatter delimited by '---'")
    try:
        meta = yaml.load(m.group(1), Loader=_UniqueSafeLoader)
    except yaml.YAMLError as exc:
        raise CompileError(f"Invalid workflow frontmatter in {path.name}: {exc}") from None
    if not isinstance(meta, dict):
        raise CompileError(f"Workflow frontmatter in {path.name} must be a YAML mapping")
    prompt_body = m.group(2).strip()
    wf_id = str(meta.get("id") or path.stem).strip()
    if not _SLUG_RE.fullmatch(wf_id):
        raise CompileError(f"Invalid workflow id {wf_id!r} in {path.name}")
    wf: dict[str, Any] = {
        "id": wf_id,
        "title": str(meta.get("title") or wf_id).strip(),
        "description": str(meta.get("description") or meta.get("title") or wf_id).strip(),
        "prompt_template": prompt_body,
    }
    for opt in ("query_refs", "starter_metrics", "allowed_roles", "output_format"):
        if meta.get(opt) is not None:
            wf[opt] = deepcopy(meta[opt])
    return wf


def _render_workflow_markdown(wf: Mapping[str, Any]) -> str:
    meta: dict[str, Any] = {
        "id": wf["id"],
        "title": wf["title"],
    }
    if wf.get("description") is not None:
        meta["description"] = wf["description"]
    for opt in ("query_refs", "starter_metrics", "allowed_roles", "output_format"):
        if wf.get(opt) is not None:
            meta[opt] = deepcopy(wf[opt])
    prompt_body = str(wf.get("prompt_template") or "").rstrip()
    return f"---\n{_dump_yaml(meta).rstrip()}\n---\n\n{prompt_body}\n"


def dir_to_spec(pkg_dir: Path | str, *, validate: bool = True) -> CompiledPackage:
    """Compile a canonical Git package directory into a validated PackageV2 bundle."""
    root = Path(pkg_dir)
    if not root.is_dir():
        raise CompileError(f"Package directory does not exist: {root}")

    manifest_path = _assert_inside_root(root, root / "forkops.yaml")
    if not manifest_path.is_file():
        raise CompileError(f"Missing required manifest: {root / 'forkops.yaml'}")
    manifest = _load_yaml_mapping(manifest_path)

    name = str(manifest.get("name") or root.name).strip()
    version = str(manifest.get("version") or "v1").strip()

    spec: dict[str, Any] = {
        "schema_version": int(manifest.get("schema_version") or 2),
        "title": str(manifest.get("title") or name).strip(),
        "summary": str(manifest.get("summary") or f"{name} package").strip(),
    }
    if manifest.get("when_to_use"):
        spec["when_to_use"] = str(manifest["when_to_use"]).strip()
    if manifest.get("extends"):
        spec["extends"] = str(manifest["extends"]).strip()
    if manifest.get("parent"):
        spec["parent"] = str(manifest["parent"]).strip()
    if manifest.get("pipeline") is not None:
        spec["pipeline"] = str(manifest["pipeline"]).strip()
    if manifest.get("starter_metrics") is not None:
        spec["starter_metrics"] = list(manifest["starter_metrics"])
    if manifest.get("base_views") is not None:
        spec["base_views"] = deepcopy(manifest["base_views"])
    if manifest.get("params") is not None:
        spec["params"] = deepcopy(manifest["params"])
    if manifest.get("outputs") is not None:
        spec["outputs"] = deepcopy(manifest["outputs"])
    if manifest.get("scenarios") is not None:
        spec["scenarios"] = deepcopy(manifest["scenarios"])
    if manifest.get("theme"):
        spec["theme"] = deepcopy(manifest["theme"])
    if manifest.get("slots") is not None:
        spec["slots"] = deepcopy(manifest["slots"])

    raw_requires = manifest.get("requires")
    if raw_requires is not None and not isinstance(raw_requires, Mapping):
        raise CompileError("Manifest field 'requires' must be a YAML mapping")
    manifest_requires: dict[str, Any] = deepcopy(dict(raw_requires)) if isinstance(raw_requires, Mapping) else {}

    # config.yaml
    cfg_path = root / "config.yaml"
    if cfg_path.is_file():
        _assert_inside_root(root, cfg_path)
        cfg = _load_yaml_mapping(cfg_path)
        if cfg:
            spec["config"] = cfg

    # rules.yaml (or inline manifest.rules — never both)
    rules_path = root / "rules.yaml"
    if rules_path.is_file():
        _assert_inside_root(root, rules_path)
        if manifest.get("rules") is not None:
            raise CompileError(
                "Declare declarative rules in either `rules.yaml` or `forkops.yaml` (`rules:`), not both."
            )
        parsed_rules = load_rules_yaml(rules_path.read_text(encoding="utf-8"), validate=False)
        if parsed_rules:
            spec["rules"] = parsed_rules
    elif manifest.get("rules") is not None:
        spec["rules"] = deepcopy(manifest["rules"])

    # context.yaml
    context_yaml: str | None = None
    ctx_path = root / "context.yaml"
    if ctx_path.is_file():
        _assert_inside_root(root, ctx_path)
        context_yaml = ctx_path.read_text(encoding="utf-8")
        # Validate well-formed YAML mapping
        _load_yaml_mapping(ctx_path)

    # queries/*.sql + optional queries/<name>.yaml sidecar metadata
    queries_dir = root / "queries"
    queries: dict[str, Any] = {}
    if queries_dir.is_dir():
        _assert_inside_root(root, queries_dir)
        for sql_file in sorted(queries_dir.glob("*.sql")):
            _assert_inside_root(root, sql_file)
            qname = sql_file.stem
            if not QUERY_NAME_RE.fullmatch(qname):
                raise CompileError(f"Invalid query filename {sql_file.name!r} (must match {QUERY_NAME_RE.pattern})")
            sql_text = sql_file.read_text(encoding="utf-8").strip()
            meta_file = queries_dir / f"{qname}.yaml"
            if meta_file.is_file():
                _assert_inside_root(root, meta_file)
                qmeta = _load_yaml_mapping(meta_file)
                qentry: dict[str, Any] = {**qmeta, "sql": sql_text}
                queries[qname] = qentry
            else:
                queries[qname] = {"sql": sql_text}
    if queries:
        spec["queries"] = queries

    # views/*.yaml + optional views/sandbox/<view_id>/{index.html,style.css,script.js}
    views_dir = root / "views"
    views_by_id: dict[str, dict[str, Any]] = {}
    if views_dir.is_dir():
        _assert_inside_root(root, views_dir)
        for view_file in sorted(views_dir.glob("*.yaml")):
            _assert_inside_root(root, view_file)
            vdata = _load_yaml_mapping(view_file)
            vid = str(vdata.get("id") or view_file.stem).strip()
            if not VIEW_ID_RE.fullmatch(vid):
                raise CompileError(f"Invalid view id {vid!r} in {view_file.name}")
            vdata["id"] = vid
            sandbox_dir = views_dir / "sandbox" / vid
            if sandbox_dir.is_dir():
                _assert_inside_root(root, sandbox_dir)
                for asset_file, key in (("index.html", "html"), ("style.css", "css"), ("script.js", "js")):
                    apath = sandbox_dir / asset_file
                    if apath.is_file():
                        _assert_inside_root(root, apath)
                        vdata[key] = apath.read_text(encoding="utf-8")
            views_by_id[vid] = vdata
    if views_by_id:
        order = [str(v) for v in (manifest.get("view_order") or []) if str(v) in views_by_id]
        ordered_ids = list(dict.fromkeys([*order, *sorted(views_by_id.keys())]))
        spec["views"] = [views_by_id[vid] for vid in ordered_ids]

    # workflows/*.md
    workflows_dir = root / "workflows"
    workflows_by_id: dict[str, dict[str, Any]] = {}
    if workflows_dir.is_dir():
        _assert_inside_root(root, workflows_dir)
        for wf_file in sorted(workflows_dir.glob("*.md")):
            _assert_inside_root(root, wf_file)
            wf = _parse_workflow_markdown(wf_file)
            workflows_by_id[wf["id"]] = wf
    if workflows_by_id:
        worder = [str(w) for w in (manifest.get("workflow_order") or []) if str(w) in workflows_by_id]
        ordered_wids = list(dict.fromkeys([*worder, *sorted(workflows_by_id.keys())]))
        spec["workflows"] = [workflows_by_id[wid] for wid in ordered_wids]

    # engine/*.py (detect Tier L3)
    engine_dir = root / "engine"
    engine_files: list[str] = []
    if engine_dir.is_dir():
        _assert_inside_root(root, engine_dir)
        for py_file in sorted(engine_dir.rglob("*.py")):
            _assert_inside_root(root, py_file)
            engine_files.append(str(py_file.relative_to(root).as_posix()))

    if validate:
        try:
            spec = validate_spec(spec)
        except PackageError as exc:
            raise CompileError(str(exc)) from None

    tier = classify_package_tier(spec, has_engine_py=bool(engine_files))
    spec_sha = compute_spec_sha256(spec)
    definition_yaml = _dump_yaml(spec)

    lock_path = root / "forkops.lock"
    if lock_path.is_file():
        _assert_inside_root(root, lock_path)
        lock_manifest = _load_yaml_mapping(lock_path)
    else:
        lock_manifest = {
            "lock_version": 1,
            "package": name,
            "upstream": {"citation": spec.get("extends")} if spec.get("extends") else None,
            "core_abi": ABI_VERSION,
            "tier": tier,
            "compiled_spec_sha256": spec_sha,
        }

    return CompiledPackage(
        name=name,
        version=version,
        tier=tier,
        spec=spec,
        definition_yaml=definition_yaml,
        context_yaml=context_yaml,
        lock_manifest=lock_manifest,
        compiled_spec_sha256=spec_sha,
        engine_files=tuple(engine_files),
        requires=manifest_requires,
    )


_MANAGED_SPEC_FILES: frozenset[str] = frozenset({
    "forkops.yaml",
    "forkops.lock",
    "config.yaml",
    "context.yaml",
    "rules.yaml",
})
_MANAGED_SPEC_DIRS: frozenset[str] = frozenset({"queries", "views", "workflows"})


def spec_to_dir(
    spec: Mapping[str, Any],
    *,
    name: str,
    version: str = "v1",
    out_dir: Path | str,
    context_yaml: str | None = None,
    lock_manifest: Mapping[str, Any] | None = None,
    agent_md: str | None = None,
    requires: Mapping[str, Any] | None = None,
) -> Path:
    """Decompile a canonical PackageV2 spec into a lossless Git directory.

    When `out_dir` does not exist yet, writes into a sibling staging dir and swaps atomically.
    When `out_dir` already exists, surgically replaces only managed spec artifacts
    (`forkops.yaml`, `forkops.lock`, `config.yaml`, `context.yaml`, `queries/`, `views/`,
    `workflows/`, and `AGENT.md` when provided) so user `tests/`, `engine/`, `.git/`,
    and custom files are preserved intact.
    """
    clean_name = str(name or "").strip()
    if not _PACKAGE_NAME_RE.fullmatch(clean_name):
        raise CompileError(
            f"Invalid package name {name!r}: must match {_PACKAGE_NAME_RE.pattern}"
        )

    # Pre-validate all file-naming identifiers BEFORE touching the filesystem (prevents path traversal).
    queries_raw = spec.get("queries") or {}
    if not isinstance(queries_raw, Mapping):
        raise CompileError("Spec field 'queries' must be a mapping")
    for qname in queries_raw:
        if not isinstance(qname, str) or not QUERY_NAME_RE.fullmatch(qname):
            raise CompileError(
                f"Invalid query name {qname!r} in spec (must match {QUERY_NAME_RE.pattern})"
            )

    views = list(spec.get("views") or [])
    for view in views:
        if not isinstance(view, Mapping):
            raise CompileError("Each entry in spec 'views' must be a mapping")
        vid = str(view.get("id") or "")
        if not VIEW_ID_RE.fullmatch(vid):
            raise CompileError(
                f"Invalid view id {vid!r} in spec (must match {VIEW_ID_RE.pattern})"
            )

    workflows = list(spec.get("workflows") or [])
    for wf in workflows:
        if not isinstance(wf, Mapping):
            raise CompileError("Each entry in spec 'workflows' must be a mapping")
        wid = str(wf.get("id") or "")
        if not _SLUG_RE.fullmatch(wid):
            raise CompileError(
                f"Invalid workflow id {wid!r} in spec (must match {_SLUG_RE.pattern})"
            )

    name = clean_name
    target = Path(out_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".forkops_stage_{name}_", dir=str(target.parent)))

    # Preserve existing manifest `requires` when updating in-place and caller did not override.
    effective_requires: dict[str, Any] = {}
    if isinstance(requires, Mapping):
        effective_requires = deepcopy(dict(requires))
    elif isinstance(lock_manifest, Mapping) and isinstance(lock_manifest.get("requires"), Mapping):
        effective_requires = deepcopy(dict(lock_manifest["requires"]))
    elif target.is_dir() and (target / "forkops.yaml").is_file():
        try:
            existing_manifest = _load_yaml_mapping(target / "forkops.yaml")
            if isinstance(existing_manifest.get("requires"), Mapping):
                effective_requires = deepcopy(dict(existing_manifest["requires"]))
        except Exception:
            effective_requires = {}
    effective_requires.setdefault("core_abi", f">={ABI_VERSION},<2.0")

    try:
        manifest: dict[str, Any] = {
            "schema_version": int(spec.get("schema_version") or 2),
            "name": name,
            "version": version,
            "title": spec.get("title") or name,
            "summary": spec.get("summary") or f"{name} package",
        }
        if spec.get("when_to_use"):
            manifest["when_to_use"] = spec["when_to_use"]
        if spec.get("extends"):
            manifest["extends"] = spec["extends"]
        if spec.get("parent") and spec.get("parent") != spec.get("extends"):
            manifest["parent"] = spec["parent"]
        if spec.get("pipeline") is not None:
            manifest["pipeline"] = spec["pipeline"]
        manifest["requires"] = effective_requires
        if spec.get("starter_metrics") is not None:
            manifest["starter_metrics"] = list(spec["starter_metrics"])
        if spec.get("base_views") is not None:
            manifest["base_views"] = deepcopy(spec["base_views"])
        if spec.get("params"):
            manifest["params"] = deepcopy(spec["params"])
        if spec.get("outputs"):
            manifest["outputs"] = deepcopy(spec["outputs"])
        if spec.get("scenarios"):
            manifest["scenarios"] = deepcopy(spec["scenarios"])
        if spec.get("theme"):
            manifest["theme"] = deepcopy(spec["theme"])
        if spec.get("slots"):
            manifest["slots"] = deepcopy(spec["slots"])
        if views:
            manifest["view_order"] = [v["id"] for v in views]
        if workflows:
            manifest["workflow_order"] = [w["id"] for w in workflows]

        _assert_inside_root(staging, staging / "forkops.yaml").write_text(_dump_yaml(manifest), encoding="utf-8")

        if spec.get("config"):
            _assert_inside_root(staging, staging / "config.yaml").write_text(_dump_yaml(spec["config"]), encoding="utf-8")

        if spec.get("rules"):
            _assert_inside_root(staging, staging / "rules.yaml").write_text(
                dump_rules_yaml(spec["rules"]), encoding="utf-8"
            )

        if context_yaml:
            _assert_inside_root(staging, staging / "context.yaml").write_text(
                context_yaml.rstrip() + "\n", encoding="utf-8"
            )

        if queries_raw:
            qdir = _assert_inside_root(staging, staging / "queries")
            qdir.mkdir(parents=True, exist_ok=True)
            for qname, qdef in sorted(queries_raw.items()):
                sql_path = _assert_inside_root(staging, qdir / f"{qname}.sql")
                if isinstance(qdef, str):
                    sql_path.write_text(qdef.rstrip() + "\n", encoding="utf-8")
                elif isinstance(qdef, Mapping):
                    sql_text = str(qdef.get("sql") or "").rstrip()
                    sql_path.write_text(sql_text + "\n", encoding="utf-8")
                    meta = {k: v for k, v in qdef.items() if k != "sql"}
                    if meta:
                        meta_path = _assert_inside_root(staging, qdir / f"{qname}.yaml")
                        meta_path.write_text(_dump_yaml(meta), encoding="utf-8")

        if views:
            vdir = _assert_inside_root(staging, staging / "views")
            vdir.mkdir(parents=True, exist_ok=True)
            for view in views:
                vid = str(view["id"])
                vcopy = deepcopy(dict(view))
                extracted_assets: dict[str, str] = {}
                for key, fname in (("html", "index.html"), ("css", "style.css"), ("js", "script.js")):
                    if isinstance(vcopy.get(key), str) and vcopy[key]:
                        extracted_assets[fname] = vcopy.pop(key)
                if extracted_assets:
                    sdir = _assert_inside_root(staging, vdir / "sandbox" / vid)
                    sdir.mkdir(parents=True, exist_ok=True)
                    for fname, content in extracted_assets.items():
                        _assert_inside_root(staging, sdir / fname).write_text(content, encoding="utf-8")
                _assert_inside_root(staging, vdir / f"{vid}.yaml").write_text(_dump_yaml(vcopy), encoding="utf-8")

        if workflows:
            wdir = _assert_inside_root(staging, staging / "workflows")
            wdir.mkdir(parents=True, exist_ok=True)
            for wf in workflows:
                wf_path = _assert_inside_root(staging, wdir / f"{wf['id']}.md")
                wf_path.write_text(_render_workflow_markdown(wf), encoding="utf-8")

        tier = classify_package_tier(spec, has_engine_py=False)
        try:
            normalized_for_hash: Mapping[str, Any] = validate_spec(spec)
        except PackageError:
            normalized_for_hash = spec
        spec_sha = compute_spec_sha256(normalized_for_hash)
        lock_doc = dict(lock_manifest) if lock_manifest else {
            "lock_version": 1,
            "package": name,
            "upstream": {"citation": spec.get("extends")} if spec.get("extends") else None,
            "core_abi": ABI_VERSION,
            "tier": tier,
            "compiled_spec_sha256": spec_sha,
        }
        _assert_inside_root(staging, staging / "forkops.lock").write_text(_dump_yaml(lock_doc), encoding="utf-8")

        if agent_md:
            _assert_inside_root(staging, staging / "AGENT.md").write_text(agent_md.rstrip() + "\n", encoding="utf-8")

        if target.exists() and target.is_dir():
            # Surgical in-place update: replace managed spec files/dirs without touching `.git/`, `tests/`, `engine/`, etc.
            managed_files = set(_MANAGED_SPEC_FILES)
            if agent_md is not None:
                managed_files.add("AGENT.md")
            for fname in managed_files:
                staged_f = staging / fname
                dest_f = target / fname
                if staged_f.is_file():
                    os.replace(staged_f, dest_f)
                elif dest_f.is_file() or dest_f.is_symlink():
                    dest_f.unlink()
            for dname in _MANAGED_SPEC_DIRS:
                staged_d = staging / dname
                dest_d = target / dname
                if dest_d.exists():
                    shutil.rmtree(dest_d)
                if staged_d.is_dir():
                    os.replace(staged_d, dest_d)
            shutil.rmtree(staging, ignore_errors=True)
            return target

        # Fresh directory: atomic rename
        os.replace(staging, target)
        return target
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
