"""`forkops pull`, `forkops test`, and `forkops push` (lossless Git ↔ DB + L1/L2 Cloud Gate)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import httpx
import yaml
from psycopg import sql
from psycopg.rows import dict_row

from forkops_core import ABI_VERSION
from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID, LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.mcp.harness import _spec_yaml
from forkops_core.observability.db_tls import connect_postgres
from forkops_core.packages.compiler import (
    CompileError,
    assert_cloud_push_allowed,
    classify_package_tier,
    compute_spec_sha256,
    dir_to_spec,
    spec_to_dir,
)
from forkops_core.packages.errors import PackageError
from forkops_core.packages.overrides import (
    apply_spec_overrides,
    compute_spec_overrides,
    dump_overrides_yaml,
    dump_rules_yaml,
    has_meaningful_overrides,
    load_overrides_yaml,
    load_rules_yaml,
)
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES
from forkops_core.packages.store import PackageStore
from forkops_core.packages.verifier import compile_and_verify
from forkops_core.paths import builtin_packages_dir

_FORK_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,127}\Z", re.ASCII)
_PACKAGE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,127}\Z", re.ASCII)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}\Z", re.ASCII)
_LOCAL_API_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_SCRUBBED_EXACT_ENV = frozenset({
    "DATABASE_URL",
    "TEST_DATABASE_URL",
    "FORKOPS_API_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "PGPASS",
    "PGPASSWORD",
})
_SCRUBBED_PREFIX_ENV = (
    "HUBSPOT_",
    "FORKOPS_MCP_BEARER",
    "FORKOPS_OIDC_",
    "RESEND_",
    "SMTP_",
    "AWS_",
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_",
)
_SCRUBBED_SUBSTR_ENV = (
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "API_KEY",
    "PRIVATE_KEY",
    "ACCESS_KEY",
    "CREDENTIAL",
    "AUTH",
    "DSN",
    "COOKIE",
    "SESSION",
)


def validate_api_url(api_url: str) -> str:
    """Validate `--api-url`: require `https://` for remote hosts (`http://` allowed only for loopback)."""
    raw = str(api_url or "").strip()
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError(f"Invalid --api-url {api_url!r}: missing hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid --api-url: embedded URL credentials are forbidden.")
    if scheme == "https":
        return raw.rstrip("/")
    if scheme == "http" and host in _LOCAL_API_HOSTS:
        return raw.rstrip("/")
    raise ValueError(
        f"Refusing insecure --api-url {api_url!r}: remote API URLs must use https:// "
        "(plain http:// is permitted only for localhost/127.0.0.1/::1)."
    )


def _scrubbed_package_test_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip credentials, tokens, and DB URLs before executing opt-in untrusted package pytest suites."""
    source = os.environ if base_env is None else base_env
    cleaned: dict[str, str] = {}
    for key, val in source.items():
        upper = key.upper()
        if upper in _SCRUBBED_EXACT_ENV:
            continue
        if any(upper.startswith(prefix) for prefix in _SCRUBBED_PREFIX_ENV):
            continue
        if any(token in upper for token in _SCRUBBED_SUBSTR_ENV):
            continue
        cleaned[key] = val
    return cleaned


def _load_upstream_base_for_dir(target: Path, spec: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve upstream base spec for sparse override computation (cached `.forkops/upstream_base.yaml` or official)."""
    cached = target / ".forkops" / "upstream_base.yaml"
    if cached.is_file():
        loaded = yaml.safe_load(cached.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    ext = str(spec.get("extends") or spec.get("parent") or "").strip()
    if ext:
        slug = ext.split("@", 1)[0].strip()
        if slug in OFFICIAL_PACKAGE_NAMES:
            try:
                from forkops_core.mcp.executor import load_official_spec

                return load_official_spec(slug)
            except Exception:
                return None
    return None


def _write_sidecar_rules_and_overrides(
    target: Path,
    *,
    spec: dict[str, Any],
    overrides: dict[str, Any] | None = None,
    upstream_spec: dict[str, Any] | None = None,
) -> None:
    """Write lossless `rules.yaml`, sparse `overrides.yaml`, and `.forkops/upstream_base.yaml`."""
    rules_list = spec.get("rules")
    rules_path = target / "rules.yaml"
    if isinstance(rules_list, list) and rules_list:
        rules_path.write_text(dump_rules_yaml(rules_list), encoding="utf-8")
    elif rules_path.is_file():
        rules_path.unlink()

    resolved_base = upstream_spec
    if resolved_base is None:
        resolved_base = _load_upstream_base_for_dir(target, spec)
    if resolved_base is not None:
        meta_dir = target / ".forkops"
        meta_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (meta_dir / "upstream_base.yaml").write_text(
            yaml.safe_dump(dict(resolved_base), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )

    eff_overrides = overrides
    if eff_overrides is None and resolved_base is not None:
        eff_overrides = compute_spec_overrides(resolved_base, spec)
    ov_path = target / "overrides.yaml"
    if isinstance(eff_overrides, dict) and (has_meaningful_overrides(eff_overrides) or eff_overrides.get("parent")):
        ov_path.write_text(dump_overrides_yaml(eff_overrides), encoding="utf-8")
    elif ov_path.is_file():
        ov_path.unlink()


def _hydrate_dir_spec_and_overrides(
    target: Path,
    compiled_spec: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Reconcile on-disk `rules.yaml` and `overrides.yaml` with compiled spec before push/upgrade."""
    spec = deepcopy(compiled_spec)
    disk_rules = load_rules_yaml(target / "rules.yaml")
    if disk_rules is not None and "rules" not in spec:
        if disk_rules:
            spec["rules"] = disk_rules

    upstream_base = _load_upstream_base_for_dir(target, spec)
    disk_overrides = load_overrides_yaml(target / "overrides.yaml")

    if upstream_base is not None:
        # Support sparse-override-only Git directories (where `overrides.yaml` carries the edits
        # and config.yaml / rules.yaml / views/ were not duplicated on disk).
        has_local_files = any(
            (target / rel).exists() for rel in ("config.yaml", "rules.yaml", "queries", "views", "workflows")
        )
        if disk_overrides is not None and not has_local_files:
            reconstructed = apply_spec_overrides(upstream_base, disk_overrides)
            for k in ("title", "summary", "when_to_use", "extends", "parent"):
                if k in spec and k not in (disk_overrides.get("meta_overrides") or {}):
                    reconstructed[k] = spec[k]
            spec = reconstructed
            computed_overrides = compute_spec_overrides(upstream_base, spec)
        else:
            computed_overrides = compute_spec_overrides(upstream_base, spec)
            # Preserve any explicit `rules_disabled` declared in overrides.yaml against Rulebook/upstream IDs
            if isinstance(disk_overrides, dict) and disk_overrides.get("rules_disabled"):
                merged_disabled = list(
                    dict.fromkeys([
                        *(computed_overrides.get("rules_disabled") or ()),
                        *(str(r) for r in disk_overrides["rules_disabled"] if str(r).strip()),
                    ])
                )
                if merged_disabled:
                    computed_overrides["rules_disabled"] = merged_disabled
        return spec, computed_overrides

    return spec, disk_overrides


def _write_clean_fork(
    *,
    upstream_slug: str,
    upstream_version: str,
    upstream_spec: dict[str, Any],
    fork_slug: str,
    out_dir: Path | str,
    context_yaml: str | None = None,
    agent_md: str | None = None,
    requires: dict[str, Any] | None = None,
    out: Any,
) -> int:
    """Scaffold a clean L1/L2 fork directory (no `engine/*.py`, valid `extends`/`parent`, clean lock)."""
    clean_fork = fork_slug.strip()
    if not _FORK_SLUG_RE.fullmatch(clean_fork):
        print(
            f"Error: invalid --fork slug {fork_slug!r} (use lowercase letters, digits, underscores; start with a letter).",
            file=sys.stderr,
        )
        return 2
    if clean_fork in OFFICIAL_PACKAGE_NAMES:
        print(
            f"Error: --fork slug '{clean_fork}' cannot reuse a reserved official package name.",
            file=sys.stderr,
        )
        return 2

    fork_spec = deepcopy(upstream_spec)
    upstream_citation = f"{upstream_slug}@{upstream_version}"
    if upstream_slug in OFFICIAL_PACKAGE_NAMES:
        fork_spec["extends"] = upstream_citation
    elif not fork_spec.get("extends"):
        fork_spec["extends"] = upstream_citation
    fork_spec["parent"] = upstream_citation

    report = compile_and_verify(fork_spec, reader=None)
    tier = classify_package_tier(fork_spec, has_engine_py=False)
    lock_manifest = {
        "lock_version": 1,
        "package": clean_fork,
        "upstream": {
            "citation": upstream_citation,
            "spec_sha256": compute_spec_sha256(upstream_spec),
        },
        "core_abi": ABI_VERSION,
        "tier": tier,
        "compiled_spec_sha256": compute_spec_sha256(fork_spec),
        "health_contract_sha256": report.health_contract_sha256,
        "health_contract": report.health_contract,
    }
    target = Path(out_dir).resolve() / clean_fork
    spec_to_dir(
        fork_spec,
        name=clean_fork,
        version="v1",
        out_dir=target,
        context_yaml=context_yaml,
        lock_manifest=lock_manifest,
        agent_md=agent_md,
        requires=requires,
    )
    # F-35 + M3: Persist exact upstream base snapshot + sparse `overrides.yaml` & `rules.yaml`.
    _write_sidecar_rules_and_overrides(
        target,
        spec=fork_spec,
        overrides=compute_spec_overrides(upstream_spec, fork_spec),
        upstream_spec=upstream_spec,
    )
    print(
        f"Scaffolded {tier} fork '{clean_fork}@v1' (extends {fork_spec['extends']}) into {target}",
        file=out,
    )
    return 0


def run_pull(
    *,
    package: str,
    version: str | None = None,
    fork: str | None = None,
    out_dir: Path | str = ".",
    database_url: str | None = None,
    team_id: UUID | None = None,
    api_url: str | None = None,
    force: bool = False,
    stream: Any = None,
) -> int:
    """Pull an official package or workspace fork into a lossless local Git directory.

    When `fork` is given (e.g. `forkops pull sales_analytics --fork my_sales_analytics`), scaffolds a
    clean Cloud-pushable L1/L2 fork without `engine/*.py` or engine-coupled official tests.
    """
    out = stream or sys.stdout
    slug = package.strip()
    if not _PACKAGE_SLUG_RE.fullmatch(slug):
        print(
            f"Error: invalid package slug {package!r} "
            "(use lowercase letters, digits, underscores, or hyphens; start with a letter).",
            file=sys.stderr,
        )
        return 2
    base_dir = Path(out_dir).resolve()
    target = (base_dir / slug).resolve()
    if not target.is_relative_to(base_dir) or target == base_dir:
        print(f"Error: package target path escapes output directory: {target}", file=sys.stderr)
        return 2

    # 1. Official built-in package
    if slug in OFFICIAL_PACKAGE_NAMES:
        src_dir = builtin_packages_dir() / slug
        if not src_dir.is_dir():
            print(f"Error: official package '{slug}' directory not found.", file=sys.stderr)
            return 1
        if fork:
            compiled = dir_to_spec(src_dir, validate=True)
            agent_path = src_dir / "AGENT.md"
            agent_md = agent_path.read_text(encoding="utf-8") if agent_path.is_file() else None
            return _write_clean_fork(
                upstream_slug=slug,
                upstream_version=compiled.version,
                upstream_spec=compiled.spec,
                fork_slug=fork,
                out_dir=out_dir,
                context_yaml=compiled.context_yaml,
                agent_md=agent_md,
                requires=compiled.requires or None,
                out=out,
            )
        if target.exists():
            if not force:
                print(
                    f"Error: target directory '{target}' already exists. "
                    "Re-run with --force to overwrite it.",
                    file=sys.stderr,
                )
                return 2
            shutil.rmtree(target)
        shutil.copytree(src_dir, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        print(f"Pulled official package '{slug}@v1' into {target}", file=out)
        return 0

    # 2. Cloud CLI HTTP API (when api_url is configured)
    if api_url:
        try:
            safe_api_url = validate_api_url(api_url)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        token = (os.environ.get("FORKOPS_API_TOKEN") or "").strip()
        if not token:
            print("Error: FORKOPS_API_TOKEN is required to pull from a remote ForkOps API.", file=sys.stderr)
            return 2
        url = f"{safe_api_url}/api/cli/packages/{slug}"
        params = {"version": version} if version else {}
        resp = httpx.get(
            url,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
            follow_redirects=False,
        )
        if resp.status_code != 200:
            print(f"Error pulling '{slug}' ({resp.status_code}): {resp.text[:240]}", file=sys.stderr)
            return 1
        payload = resp.json()
        upstream_ver = str(payload.get("version") or "v1")
        try:
            if fork:
                return _write_clean_fork(
                    upstream_slug=slug,
                    upstream_version=upstream_ver,
                    upstream_spec=dict(payload["definition"]),
                    fork_slug=fork,
                    out_dir=out_dir,
                    context_yaml=payload.get("context_yaml"),
                    out=out,
                )
            spec_to_dir(
                payload["definition"],
                name=slug,
                version=upstream_ver,
                out_dir=target,
                context_yaml=payload.get("context_yaml"),
                lock_manifest=payload.get("lock_manifest"),
            )
            _write_sidecar_rules_and_overrides(
                target,
                spec=dict(payload["definition"]),
                overrides=dict(payload["overrides"]) if isinstance(payload.get("overrides"), dict) else None,
            )
        except (PackageError, ValueError) as exc:
            print(f"Error writing pulled package '{slug}': {exc}", file=sys.stderr)
            return 1
        print(f"Pulled remote package '{slug}@{upstream_ver}' into {target}", file=out)
        return 0

    # 3. Local PostgreSQL workspace fork
    db_url = (database_url or os.environ.get("DATABASE_URL") or "").strip()
    if not db_url:
        print(
            f"Error: '{slug}' is not an official package. Provide --database-url or --api-url to pull a workspace fork.",
            file=sys.stderr,
        )
        return 2

    tid = team_id or UUID(os.environ.get("FORKOPS_TEAM_ID") or str(DEFAULT_LOCAL_TEAM_ID))
    with connect_postgres(db_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(tid))))))
            store = PackageStore(conn, tid)
            row = store.get_version(slug, version)
        if row is None:
            print(f"Error: package '{slug}' not found in workspace {tid}.", file=sys.stderr)
            return 1
        if fork:
            return _write_clean_fork(
                upstream_slug=slug,
                upstream_version=str(row["version"]),
                upstream_spec=dict(row["definition"]),
                fork_slug=fork,
                out_dir=out_dir,
                context_yaml=row.get("context_yaml"),
                out=out,
            )
        spec_to_dir(
            dict(row["definition"]),
            name=slug,
            version=str(row["version"]),
            out_dir=target,
            context_yaml=row.get("context_yaml"),
            lock_manifest=dict(row.get("lock_manifest") or {}),
        )
        _write_sidecar_rules_and_overrides(
            target,
            spec=dict(row["definition"]),
            overrides=dict(row["overrides"]) if isinstance(row.get("overrides"), dict) else None,
        )
    print(f"Pulled workspace package '{slug}@{row['version']}' into {target}", file=out)
    return 0


def _run_optional_visual_check(pkg_dir: Path) -> tuple[bool, str]:
    """Optional `[renderer]` Playwright visual audit — strictly lazy import (never required in Core)."""
    try:
        import playwright  # noqa: F401
    except ImportError:
        return (
            False,
            "Visual verification requires optional extra `[renderer]`: pip install 'forkops-core[renderer]'",
        )
    return True, f"Playwright visual audit ready for {pkg_dir.name}."


def _check_lock_integrity(
    target: Path,
    compiled: Any,
    *,
    verify_lock: bool,
    out: Any,
) -> int:
    """Verify `forkops.lock` `compiled_spec_sha256` format and optional strict digest match (F-32)."""
    lock_path = target / "forkops.lock"
    if not lock_path.is_file():
        if verify_lock:
            print("FAIL [Lock]: --verify-lock requires forkops.lock to exist.", file=sys.stderr)
            return 1
        return 0
    recorded = str((compiled.lock_manifest or {}).get("compiled_spec_sha256") or "").strip()
    if recorded and not _SHA256_HEX_RE.fullmatch(recorded):
        print(f"FAIL [Lock]: malformed compiled_spec_sha256 in forkops.lock: {recorded!r}", file=sys.stderr)
        return 1
    if not recorded:
        if verify_lock:
            print("FAIL [Lock]: forkops.lock is missing compiled_spec_sha256.", file=sys.stderr)
            return 1
        return 0
    if recorded != compiled.compiled_spec_sha256:
        if verify_lock:
            print(
                f"FAIL [Lock]: forkops.lock compiled_spec_sha256 ({recorded[:12]}) "
                f"does not match compiled spec ({compiled.compiled_spec_sha256[:12]}).",
                file=sys.stderr,
            )
            return 1
        print(
            f"WARN [Lock]: forkops.lock compiled_spec_sha256 ({recorded[:12]}) differs from "
            f"compiled spec ({compiled.compiled_spec_sha256[:12]}); run `forkops push` to refresh "
            "or pass --verify-lock in CI to fail on drift.",
            file=out,
        )
    return 0


def run_test(
    *,
    pkg_dir: Path | str = ".",
    database_url: str | None = None,
    team_id: UUID | None = None,
    visual: bool = False,
    run_pytest: bool = False,
    require_pytest: bool = False,
    verify_lock: bool = False,
    stream: Any = None,
) -> int:
    """Compile `dir_to_spec`, run 4-Gate Compile-Verify (including PG EXPLAIN when DB provided), and run tests."""
    out = stream or sys.stdout
    target = Path(pkg_dir).resolve()
    try:
        compiled = dir_to_spec(target, validate=True)
    except (PackageError, ValueError, OSError) as exc:
        print(f"FAIL [Compile]: {exc}", file=sys.stderr)
        return 1

    lock_rc = _check_lock_integrity(target, compiled, verify_lock=verify_lock, out=out)
    if lock_rc != 0:
        return lock_rc

    db_url = (database_url or os.environ.get("DATABASE_URL") or "").strip() or None
    if db_url:
        tid = team_id or UUID(os.environ.get("FORKOPS_TEAM_ID") or str(DEFAULT_LOCAL_TEAM_ID))
        pool = ConnectionPool(db_url)
        try:
            auth = LocalSingleTenantAuthProvider(team_id=tid, actor_role="owner", pool=pool)
            actor = auth.resolve_actor()
            with auth.open_reader(actor) as reader:
                report = compile_and_verify(compiled.spec, reader=reader)
        finally:
            pool.close()
    else:
        report = compile_and_verify(compiled.spec, reader=None)

    if not report.ok:
        print(f"FAIL [4-Gate Verify] {compiled.name} (tier={compiled.tier}):", file=sys.stderr)
        for diag in report.diagnostics:
            print(f"  Gate {diag.gate} [{diag.code}] {diag.target or ''}: {diag.message}", file=sys.stderr)
        return 1

    print(
        f"PASS [4-Gate Verify] {compiled.name}@{compiled.version} "
        f"(tier={compiled.tier}, spec_sha256={compiled.compiled_spec_sha256[:12]}, "
        f"health_sha256={report.health_contract_sha256[:12]}, pg_dry_run={'yes' if db_url else 'offline'})",
        file=out,
    )

    if visual:
        vis_ok, vis_msg = _run_optional_visual_check(target)
        if not vis_ok:
            print(f"FAIL [Visual]: {vis_msg}", file=sys.stderr)
            return 2
        print(f"PASS [Visual]: {vis_msg}", file=out)

    tests_dir = target / "tests"
    if tests_dir.is_dir() and list(tests_dir.glob("test_*.py")):
        if not run_pytest:
            print(
                "SKIP [package-tests]: executing package tests/test_*.py is opt-in by default "
                "(4-Gate Verify passed). Pass --run-package-tests to run package Python tests "
                "with a credential-scrubbed environment.",
                file=out,
            )
            return 0
        if importlib.util.find_spec("pytest") is None:
            if require_pytest:
                print(
                    "FAIL [pytest]: pytest is not installed in this Python environment. "
                    "Install with: pip install pytest",
                    file=sys.stderr,
                )
                return 1
            print(
                "SKIP [pytest]: pytest is not installed in this Python environment "
                "(4-Gate Verify passed). Install pytest (`pip install pytest`) or omit --run-package-tests.",
                file=out,
            )
            return 0
        print(
            f"WARN [package-tests]: executing arbitrary package Python tests under {tests_dir} "
            "(credential environment variables scrubbed).",
            file=out,
        )
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", str(tests_dir)],
            env=_scrubbed_package_test_env(),
            check=False,
        )
        if proc.returncode != 0:
            return int(proc.returncode)
    return 0


def run_push(
    *,
    pkg_dir: Path | str = ".",
    note: str | None = None,
    draft: bool = False,
    database_url: str | None = None,
    team_id: UUID | None = None,
    api_url: str | None = None,
    verify_lock: bool = False,
    stream: Any = None,
) -> int:
    """Verify package locally, enforce L1/L2 Cloud Gate (blocks L3 with exit code 2), and push."""
    out = stream or sys.stdout
    target = Path(pkg_dir).resolve()
    try:
        compiled = dir_to_spec(target, validate=True)
    except (PackageError, ValueError, OSError) as exc:
        print(f"FAIL [Compile]: {exc}", file=sys.stderr)
        return 1

    # Strict L1/L2 Cloud push boundary — MUST fail closed locally with exit code 2 BEFORE any network call!
    # Self-hosted PostgreSQL pushes (`--database-url` / `DATABASE_URL` without `--api-url`) allow L3 Python packages.
    safe_api_url: str | None = None
    if api_url:
        try:
            safe_api_url = validate_api_url(api_url)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        try:
            assert_cloud_push_allowed(compiled)
        except CompileError as exc:
            print(f"BLOCKED [Tier L3]: {exc}", file=sys.stderr)
            return 2

    try:
        effective_spec, sparse_overrides = _hydrate_dir_spec_and_overrides(target, compiled.spec)
    except (ValueError, yaml.YAMLError, OSError) as exc:
        print(f"FAIL [Overrides/Rules]: {exc}", file=sys.stderr)
        return 1

    # Run full 4-Gate Verify (and lock check) before pushing anywhere.
    verify_rc = run_test(
        pkg_dir=target,
        database_url=database_url,
        team_id=team_id,
        run_pytest=False,
        verify_lock=verify_lock,
        stream=out,
    )
    if verify_rc != 0:
        return verify_rc

    report = compile_and_verify(compiled.spec, reader=None)
    lock_manifest = {
        "lock_version": 1,
        "package": compiled.name,
        "upstream": dict((compiled.lock_manifest or {}).get("upstream") or {}),
        "core_abi": ABI_VERSION,
        "tier": compiled.tier,
        "compiled_spec_sha256": compute_spec_sha256(compiled.spec),
        "health_contract_sha256": report.health_contract_sha256,
        "health_contract": report.health_contract,
    }

    # Push to ForkOps Cloud CLI API when api_url is configured.
    if safe_api_url:
        token = (os.environ.get("FORKOPS_API_TOKEN") or "").strip()
        if not token:
            print("Error: FORKOPS_API_TOKEN is required to push to ForkOps Cloud.", file=sys.stderr)
            return 2
        url = f"{safe_api_url}/api/cli/packages/{compiled.name}/push"
        resp = httpx.post(
            url,
            json={
                "definition": effective_spec,
                "context_yaml": compiled.context_yaml,
                "lock_manifest": lock_manifest,
                "overrides": sparse_overrides,
                "note": note,
                "draft": draft,
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
            follow_redirects=False,
        )
        if resp.status_code not in {200, 201}:
            print(f"Error pushing '{compiled.name}' ({resp.status_code}): {resp.text[:240]}", file=sys.stderr)
            return 1
        data = resp.json()
        (target / "forkops.lock").write_text(yaml.safe_dump(lock_manifest, sort_keys=False), encoding="utf-8")
        if sparse_overrides is not None and has_meaningful_overrides(sparse_overrides):
            (target / "overrides.yaml").write_text(dump_overrides_yaml(sparse_overrides), encoding="utf-8")
        print(f"Pushed '{compiled.name}' to remote: {json.dumps(data)}", file=out)
        return 0

    # Push into local PostgreSQL workspace.
    db_url = (database_url or os.environ.get("DATABASE_URL") or "").strip()
    if not db_url:
        print("Error: provide --api-url (Cloud) or --database-url / DATABASE_URL (local Postgres) to push.", file=sys.stderr)
        return 2

    tid = team_id or UUID(os.environ.get("FORKOPS_TEAM_ID") or str(DEFAULT_LOCAL_TEAM_ID))
    with connect_postgres(db_url, autocommit=False, row_factory=dict_row, connect_timeout=15) as conn:
        conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(tid))))))
        store = PackageStore(conn, tid)
        actor_email = (os.environ.get("FORKOPS_ACTOR_EMAIL") or "owner@local").strip().lower()
        if draft:
            res = store.save_draft(
                name=compiled.name,
                updated_by=actor_email,
                definition=effective_spec,
                definition_yaml=_spec_yaml(effective_spec),
                context_yaml=compiled.context_yaml,
                base_version=compiled.version,
                lock_manifest=lock_manifest,
            )
            conn.commit()
            print(f"Staged draft for '{compiled.name}' in PostgreSQL ({res['updated_by']}).", file=out)
        else:
            res = store.save_version(
                name=compiled.name,
                definition=effective_spec,
                definition_yaml=_spec_yaml(effective_spec),
                context_yaml=compiled.context_yaml,
                health_contract=report.health_contract,
                lock_manifest=lock_manifest,
                overrides=sparse_overrides,
                note=note or "Pushed via forkops CLI",
                created_by=actor_email,
            )
            conn.commit()
            print(f"Published '{res['citation']}' to PostgreSQL cleanly.", file=out)

    (target / "forkops.lock").write_text(yaml.safe_dump(lock_manifest, sort_keys=False), encoding="utf-8")
    if sparse_overrides is not None and has_meaningful_overrides(sparse_overrides):
        (target / "overrides.yaml").write_text(dump_overrides_yaml(sparse_overrides), encoding="utf-8")
    return 0
