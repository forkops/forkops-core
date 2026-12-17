"""Locate bundled SQL, official packages, UI assets, and demo fixtures in both source & wheel installs."""

from __future__ import annotations

from pathlib import Path

_PKG_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _PKG_DIR.parent.parent


def _resolve_asset_dir(repo_rel: str, wheel_rel: str) -> Path:
    repo_candidate = _REPO_ROOT / repo_rel
    if repo_candidate.is_dir():
        return repo_candidate
    wheel_candidate = _PKG_DIR / wheel_rel
    if wheel_candidate.is_dir():
        return wheel_candidate
    return repo_candidate


def sql_dir() -> Path:
    return _resolve_asset_dir("sql", "_sql")


def core_schema_path() -> Path:
    return sql_dir() / "0001_core_v1.sql"


def oauth_proxy_schema_path() -> Path:
    return sql_dir() / "0002_core_oauth_proxy.sql"


def sql_migration_paths() -> tuple[Path, ...]:
    """Return all ordered Core SQL migrations (`0001_*.sql`, `0002_*.sql`, ...)."""
    return tuple(sorted(sql_dir().glob("[0-9][0-9][0-9][0-9]_*.sql")))


def builtin_packages_dir() -> Path:
    return _resolve_asset_dir("packages", "_builtin_packages")


def ui_assets_dir() -> Path:
    return _resolve_asset_dir("ui/dist", "_ui_assets")


def fonts_dir() -> Path:
    return _PKG_DIR / "fonts"


def fairharbor_fixtures_dir() -> Path:
    return _resolve_asset_dir("fixtures/fairharbor", "_fixtures/fairharbor")


def docker_dir() -> Path:
    return _resolve_asset_dir("docker", "_docker")
