"""Typed errors and canonical package-name validation for ForkOps Core packages."""

from __future__ import annotations

import re
from typing import Any


class PackageError(ValueError):
    """Safe, actionable package validation or loading error suitable for CLI/MCP responses."""


class PackageStoreError(PackageError):
    """Safe persistence error without raw SQL, document bodies, or connection details."""


class VersionConflict(PackageStoreError):
    """Raised on concurrent version write conflicts."""


class CompileError(PackageError):
    """Raised when Git directory <-> PackageV2 compilation fails."""


class VerificationError(PackageError):
    """Raised when one or more of the 4 Compile-Verify gates fail."""

    def __init__(self, message: str, *, diagnostics: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = list(diagnostics or [])


def package_name(name: Any) -> str:
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 128
        or any(ord(c) < 32 for c in name)
    ):
        raise PackageError("Choose a package name of 1–128 characters")
    slug = re.sub(r"[\s-]+", "_", name.strip().lower())
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", slug):
        raise PackageError("Use letters, numbers, spaces, hyphens or underscores; start with a letter")
    return slug
