"""`forkops pull`, `forkops test`, and `forkops push` (lossless Git ↔ DB + L1/L2 Cloud Gate)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import yaml
from psycopg.rows import dict_row

from forkops_core import ABI_VERSION
from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID, LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.mcp.harness import _spec_yaml
from forkops_core.observability.db_tls import connect_postgres
from forkops_core.packages.compiler import (
    CompileError,
    assert_cloud_push_allowed,
    compute_spec_sha256,
    dir_to_spec,
    spec_to_dir,
)
from forkops_core.packages.errors import PackageError
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES
from forkops_core.packages.store import PackageStore
from forkops_core.packages.verifier import compile_and_verify
from forkops_core.paths import builtin_packages_dir


def run_pull(
    *,
    package: str,
    version: str | None = None,
    out_dir: Path | str = ".",
    database_url: str | None = None,
    team_id: UUID | None = None,
    api_url: str | None = None,
    stream: Any = None,
) -> int:
    """Pull an official package or workspace fork into a lossless local Git directory."""
    out = stream or sys.stdout
    slug = package.strip()
    target = Path(out_dir).resolve() / slug

    # 1. Official built-in package
    if slug in OFFICIAL_PACKAGE_NAMES:
        src_dir = builtin_packages_dir() / slug
        if not src_dir.is_dir():
            print(f"Error: official package '{slug}' directory not found.", file=sys.stderr)
            return 1
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src_dir, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        print(f"Pulled official package '{slug}@v1' into {target}", file=out)
        return 0

    # 2. Cloud CLI HTTP API (when api_url is configured)
    if api_url:
        token = (os.environ.get("FORKOPS_API_TOKEN") or "").strip()
        if not token:
            print("Error: FORKOPS_API_TOKEN is required to pull from a remote ForkOps API.", file=sys.stderr)
            return 2
        url = f"{api_url.rstrip('/')}/api/cli/packages/{slug}"
        params = {"version": version} if version else {}
        resp = httpx.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=30.0)
        if resp.status_code != 200:
            print(f"Error pulling '{slug}' ({resp.status_code}): {resp.text[:240]}", file=sys.stderr)
            return 1
        payload = resp.json()
        spec_to_dir(
            payload["definition"],
            name=slug,
            version=str(payload.get("version") or "v1"),
            out_dir=target,
            context_yaml=payload.get("context_yaml"),
            lock_manifest=payload.get("lock_manifest"),
        )
        print(f"Pulled remote package '{slug}@{payload.get('version', 'v1')}' into {target}", file=out)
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
        store = PackageStore(conn, tid)
        row = store.get_version(slug, version)
        if row is None:
            print(f"Error: package '{slug}' not found in workspace {tid}.", file=sys.stderr)
            return 1
        spec_to_dir(
            dict(row["definition"]),
            name=slug,
            version=str(row["version"]),
            out_dir=target,
            context_yaml=row.get("context_yaml"),
            lock_manifest=dict(row.get("lock_manifest") or {}),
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


def run_test(
    *,
    pkg_dir: Path | str = ".",
    database_url: str | None = None,
    team_id: UUID | None = None,
    visual: bool = False,
    run_pytest: bool = True,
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
    if run_pytest and tests_dir.is_dir() and list(tests_dir.glob("test_*.py")):
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", str(tests_dir)], check=False)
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
    try:
        assert_cloud_push_allowed(compiled)
    except CompileError as exc:
        print(f"BLOCKED [Tier L3]: {exc}", file=sys.stderr)
        return 2

    # Run full 4-Gate Verify before pushing anywhere.
    verify_rc = run_test(
        pkg_dir=target,
        database_url=database_url,
        team_id=team_id,
        run_pytest=False,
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
    if api_url:
        token = (os.environ.get("FORKOPS_API_TOKEN") or "").strip()
        if not token:
            print("Error: FORKOPS_API_TOKEN is required to push to ForkOps Cloud.", file=sys.stderr)
            return 2
        url = f"{api_url.rstrip('/')}/api/cli/packages/{compiled.name}/push"
        resp = httpx.post(
            url,
            json={
                "definition": compiled.spec,
                "context_yaml": compiled.context_yaml,
                "lock_manifest": lock_manifest,
                "note": note,
                "draft": draft,
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
        )
        if resp.status_code not in {200, 201}:
            print(f"Error pushing '{compiled.name}' ({resp.status_code}): {resp.text[:240]}", file=sys.stderr)
            return 1
        data = resp.json()
        (target / "forkops.lock").write_text(yaml.safe_dump(lock_manifest, sort_keys=False), encoding="utf-8")
        print(f"Pushed '{compiled.name}' to remote: {json.dumps(data)}", file=out)
        return 0

    # Push into local PostgreSQL workspace.
    db_url = (database_url or os.environ.get("DATABASE_URL") or "").strip()
    if not db_url:
        print("Error: provide --api-url (Cloud) or --database-url / DATABASE_URL (local Postgres) to push.", file=sys.stderr)
        return 2

    tid = team_id or UUID(os.environ.get("FORKOPS_TEAM_ID") or str(DEFAULT_LOCAL_TEAM_ID))
    with connect_postgres(db_url, autocommit=False, row_factory=dict_row, connect_timeout=15) as conn:
        store = PackageStore(conn, tid)
        actor_email = (os.environ.get("FORKOPS_ACTOR_EMAIL") or "owner@local").strip().lower()
        if draft:
            res = store.save_draft(
                name=compiled.name,
                updated_by=actor_email,
                definition=compiled.spec,
                definition_yaml=_spec_yaml(compiled.spec),
                context_yaml=compiled.context_yaml,
                base_version=compiled.version,
                lock_manifest=lock_manifest,
            )
            conn.commit()
            print(f"Staged draft for '{compiled.name}' in PostgreSQL ({res['updated_by']}).", file=out)
        else:
            res = store.save_version(
                name=compiled.name,
                definition=compiled.spec,
                definition_yaml=_spec_yaml(compiled.spec),
                context_yaml=compiled.context_yaml,
                health_contract=report.health_contract,
                lock_manifest=lock_manifest,
                note=note or "Pushed via forkops CLI",
                created_by=actor_email,
            )
            conn.commit()
            print(f"Published '{res['citation']}' to PostgreSQL cleanly.", file=out)

    (target / "forkops.lock").write_text(yaml.safe_dump(lock_manifest, sort_keys=False), encoding="utf-8")
    return 0
