"""Unified Package v2 runtime, lossless Git <-> DB compiler, 4-Gate verifier, store, and upgrade preview."""

from .access import (
    AccessDeniedError,
    PackageAccessStore,
    normalize_email,
    require_owner,
    require_writable,
    validate_package_title,
    validate_row_scope,
)
from .compiler import (
    CompiledPackage,
    PackageTier,
    assert_cloud_push_allowed,
    classify_package_tier,
    compute_spec_sha256,
    dir_to_spec,
    spec_to_dir,
)
from .errors import CompileError, PackageError, PackageStoreError, VerificationError, VersionConflict
from .overrides import (
    apply_spec_overrides,
    build_run_lineage,
    compute_applied_rules_digest,
    compute_spec_overrides,
)
from .registry import (
    BASE_ENGINE_NAMES,
    OFFICIAL_PACKAGE_NAMES,
    BaseEngine,
    get_base_engine,
    list_base_engines,
    register_base_engine,
)
from .schema import (
    ALLOWED_EXTENDS,
    PackageV2,
    apply_layout_changes,
    apply_patch_ops,
    diff_specs,
    lint_views,
    validate_html_css_security,
    validate_spec,
)
from .store import PackageStore
from .upgrade import MetricNumericDiff, UpgradePreview, diff_numeric_outputs, preview_upgrade
from .verifier import GateDiagnostic, VerificationReport, build_health_contract, compile_and_verify

__all__ = [
    "ALLOWED_EXTENDS",
    "AccessDeniedError",
    "BASE_ENGINE_NAMES",
    "BaseEngine",
    "CompileError",
    "CompiledPackage",
    "GateDiagnostic",
    "MetricNumericDiff",
    "OFFICIAL_PACKAGE_NAMES",
    "PackageAccessStore",
    "PackageError",
    "PackageStore",
    "PackageStoreError",
    "PackageTier",
    "PackageV2",
    "UpgradePreview",
    "VerificationError",
    "VerificationReport",
    "VersionConflict",
    "apply_layout_changes",
    "apply_patch_ops",
    "apply_spec_overrides",
    "assert_cloud_push_allowed",
    "build_health_contract",
    "build_run_lineage",
    "classify_package_tier",
    "compile_and_verify",
    "compute_applied_rules_digest",
    "compute_spec_overrides",
    "compute_spec_sha256",
    "diff_numeric_outputs",
    "diff_specs",
    "dir_to_spec",
    "get_base_engine",
    "lint_views",
    "list_base_engines",
    "normalize_email",
    "preview_upgrade",
    "register_base_engine",
    "require_owner",
    "require_writable",
    "spec_to_dir",
    "validate_html_css_security",
    "validate_package_title",
    "validate_row_scope",
    "validate_spec",
]
