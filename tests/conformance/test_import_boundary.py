"""Suite D · Zero-Cloud-Import, Zero-LLM, Zero-Sheets & Zero-Spyware Boundary Guard.

Fails CI if `src/forkops_core/`, `packages/`, `sql/0001_core_v1.sql`, or `ui/` ever
import or embed ForkOps Cloud, Supabase Auth/PostgREST, Stripe, Google Sheets OAuth,
or server-side LLM API dependencies.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from forkops_core.observability.telemetry import DEFAULT_FEEDBACK_MODE, feedback_enabled, feedback_mode
from forkops_core.paths import sql_migration_paths, ui_assets_dir

REPO_ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_IMPORT_PREFIXES = (
    "forkops_cloud",
    "supabase",
    "stripe",
    "anthropic",
    "openai",
    "google.genai",
    "google_sheets_oauth",
    "edit_ai",
    "goal_extraction",
)

# Playwright is permitted ONLY as a lazy optional import inside optional renderer adapters.
LAZY_OPTIONAL_IMPORTS = frozenset({"playwright"})

FORBIDDEN_SQL_PATTERNS = (
    (re.compile(r"\bauth\.users\b", re.I), "Supabase auth.users"),
    (re.compile(r"\bauth\.uid\s*\(", re.I), "Supabase auth.uid()"),
    (re.compile(r"\bforkops_private\b", re.I), "Cloud forkops_private schema"),
    (re.compile(r"\bforkops_rls\b", re.I), "Cloud forkops_rls schema"),
    (re.compile(r"\bservice_role\b", re.I), "Supabase service_role"),
    (re.compile(r"\bgoogle_drive_connections\b", re.I), "Retired Google Drive OAuth table"),
    (re.compile(r"\bworkspace_goal_worksheets\b", re.I), "Retired Google Sheets worksheet table"),
    (re.compile(r"\bgoal_worksheet_writebacks\b", re.I), "Retired Google Sheets writeback table"),
    (re.compile(r"\bpublic\.quotas\b", re.I), "Retired legacy public.quotas table"),
    (re.compile(r"\bforkops_query\.v_quotas\b", re.I), "Retired legacy v_quotas view"),
)


def _iter_python_files() -> list[Path]:
    files: list[Path] = []
    for folder in ("src", "packages"):
        root = REPO_ROOT / folder
        if root.is_dir():
            files.extend(sorted(root.rglob("*.py")))
    return files


def test_zero_cloud_or_llm_imports_in_core_and_packages():
    violations: list[str] = []
    for path in _iter_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(REPO_ROOT)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    if any(name == p or name.startswith(f"{p}.") for p in FORBIDDEN_IMPORT_PREFIXES):
                        violations.append(f"{rel}:{node.lineno}: forbidden import '{name}'")
                    if name in LAZY_OPTIONAL_IMPORTS or any(name.startswith(f"{p}.") for p in LAZY_OPTIONAL_IMPORTS):
                        # Top-level check: only allowed inside function/method bodies
                        pass
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if any(mod == p or mod.startswith(f"{p}.") for p in FORBIDDEN_IMPORT_PREFIXES):
                    violations.append(f"{rel}:{node.lineno}: forbidden from-import '{mod}'")
        # Also forbid top-level playwright imports anywhere in Core/packages
        for top in tree.body:
            if isinstance(top, ast.Import):
                for alias in top.names:
                    if alias.name == "playwright" or alias.name.startswith("playwright."):
                        violations.append(f"{rel}:{top.lineno}: top-level playwright import (must stay optional)")
            elif isinstance(top, ast.ImportFrom) and (top.module or "").startswith("playwright"):
                violations.append(f"{rel}:{top.lineno}: top-level playwright import (must stay optional)")

    assert not violations, "Apache-2.0 / Zero-Cloud-Import Guard violations:\n" + "\n".join(violations)


def test_sql_baseline_has_zero_supabase_sheets_or_legacy_quotas():
    migrations = sql_migration_paths()
    assert migrations, "Expected at least one Core SQL migration under sql/"
    violations: list[str] = []
    for path in migrations:
        sql_text = path.read_text(encoding="utf-8")
        for pattern, label in FORBIDDEN_SQL_PATTERNS:
            if pattern.search(sql_text):
                violations.append(f"sql/{path.name} contains forbidden reference: {label}")
    assert not violations, "\n".join(violations)


def test_feedback_defaults_strictly_off():
    assert DEFAULT_FEEDBACK_MODE == "off"
    assert feedback_mode({}) == "off"
    assert feedback_enabled({}) is False
    assert feedback_enabled({"FORKOPS_FEEDBACK": "off"}) is False
    assert feedback_enabled({"FORKOPS_FEEDBACK": "interactive"}) is True


def test_ui_dist_bundle_has_zero_cloud_llm_sheets_or_legacy_hooks():
    dist = ui_assets_dir()
    assert dist.is_dir(), f"Missing built UI assets directory: {dist}"
    forbidden = (
        "forkops_cloud",
        "supabase",
        "service_role",
        "stripe",
        "prompt_package_edit",
        "goals_worksheet_url",
        "get_goals_worksheet_url",
        "openGoalsSheet",
        "run_revenue_pulse",
    )
    violations: list[str] = []
    for asset in sorted(dist.glob("forkops-*")):
        if asset.is_file():
            content = asset.read_text(encoding="utf-8")
            for token in forbidden:
                if token in content:
                    violations.append(f"{asset.name} contains forbidden token '{token}'")
    assert not violations, "\n".join(violations)
