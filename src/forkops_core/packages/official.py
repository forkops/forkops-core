"""Wheel-safe and dev-checkout-safe loader & registrar for the 2 Official ForkOps Packages."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

from forkops_core.packages.registry import BaseEngine, register_base_engine
from forkops_core.paths import builtin_packages_dir

_LOADED = False


def import_official_engine(slug: str, submodule: str | None = None) -> ModuleType:
    """Import an official package's `engine` (or submodule) cleanly in both wheel & dev installs."""
    suffix = f".{submodule}" if submodule else ""
    pkg_dir = builtin_packages_dir()
    if pkg_dir.name == "packages" and (pkg_dir / slug / "engine").is_dir():
        root_str = str(pkg_dir.parent)
        if root_str not in sys.path:
            sys.path.insert(0, root_str)
        candidates = [
            f"packages.{slug}.engine{suffix}",
            f"forkops_core._builtin_packages.{slug}.engine{suffix}",
        ]
    else:
        candidates = [
            f"forkops_core._builtin_packages.{slug}.engine{suffix}",
            f"packages.{slug}.engine{suffix}",
        ]

    last_err: Exception | None = None
    for mod_name in candidates:
        try:
            return importlib.import_module(mod_name)
        except ModuleNotFoundError as exc:
            last_err = exc
    raise ModuleNotFoundError(
        f"Unable to load official ForkOps package engine {slug!r} (tried {', '.join(candidates)})"
    ) from last_err


def register_official_base_engines(*, force: bool = False) -> None:
    """Register the official `sales_forecast@v1` BaseEngine cleanly into the global PackageRegistry."""
    global _LOADED
    if _LOADED and not force:
        return

    sf = import_official_engine("sales_forecast")

    register_base_engine(
        BaseEngine(
            name="sales_forecast",
            version="v1",
            title="Sales Forecast",
            summary=(
                "Unified Sales Forecast joining arbitrary N-layer human forecast roll-ups, cascading "
                "cadence deadlines, Empirical Bayes stage+slip quarter-end landing distributions "
                "(P10/P50/P90 + create-and-close composite), bitemporal What-Moved pipeline movement, "
                "prioritized deal inspection docket, live decisions ledger, and trailing accuracy."
            ),
            when_to_use=(
                "Use for weekly sales forecasting, submitting or reviewing N-layer team calls, "
                "inspecting Empirical Bayes P10/P50/P90 landing ranges and model backtests, "
                "running live forecast calls, chasing overdue/stale roll-ups, recording deal verdicts "
                "and follow-up actions via manage_forecast, and locking weekly forecast cycles."
            ),
            execution_mode="sync",
            config_schema=sf.SALES_FORECAST_CONFIG_SCHEMA,
            default_config=sf.SALES_FORECAST_DEFAULT_CONFIG,
            outputs_schema=sf.SALES_FORECAST_OUTPUTS_SCHEMA,
            default_scenarios=sf.SALES_FORECAST_DEFAULT_SCENARIOS,
            default_views=sf.SALES_FORECAST_DEFAULT_VIEWS,
            default_workflows=sf.SALES_FORECAST_DEFAULT_WORKFLOWS,
            context=sf.SALES_FORECAST_CONTEXT,
            compute_fn=sf.compute_sales_forecast,
            params=(
                {"name": "as_of", "label": "As-of Date (YYYY-MM-DD)", "type": "date", "default": None, "scope": "global"},
                {"name": "period", "label": "Fiscal Period (e.g. FY27 Q4)", "type": "period", "default": None, "scope": "global"},
                {"name": "cycle_key", "label": "Forecast Cycle Key", "type": "string", "default": None, "scope": "global"},
            ),
        )
    )
    _LOADED = True


def reset_official_engine_loader() -> None:
    global _LOADED
    _LOADED = False
