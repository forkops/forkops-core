"""Wheel-safe and dev-checkout-safe loader & registrar for the 4 Official ForkOps Packages."""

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
    """Register all 3 non-Revenue-Pulse BaseEngines cleanly into the global PackageRegistry."""
    global _LOADED
    if _LOADED and not force:
        return

    ml = import_official_engine("ml_forecast")
    hf = import_official_engine("human_forecast")
    fc = import_official_engine("forecast_call")

    engines = (
        BaseEngine(
            name="ml_forecast",
            version="v1",
            title="Pipeline Forecast",
            summary=(
                "Multi-model statistical quarter-end landing forecast (Empirical Bayes stage+slip, "
                "create-and-close composite, historical pacing run-rate), deal risk scoring, and multi-quarter backtesting."
            ),
            when_to_use=(
                "Use to forecast quarter-end bookings (P10/P50/P90 + create-and-close composite + pacing run-rate), "
                "score open deals by Empirical Bayes stage+slip win probability and risk flags, audit historical "
                "backtest accuracy, run slip/upside what-if scenarios, or materialize forecast outputs for Revenue Pulse and Forecast Calls."
            ),
            execution_mode="async_capable",
            config_schema=ml.ML_FORECAST_CONFIG_SCHEMA,
            default_config=ml.ML_FORECAST_DEFAULT_CONFIG,
            outputs_schema=ml.ML_FORECAST_OUTPUTS_SCHEMA,
            default_scenarios=ml.ML_FORECAST_DEFAULT_SCENARIOS,
            default_views=ml.ML_FORECAST_DEFAULT_VIEWS,
            default_workflows=ml.ML_FORECAST_DEFAULT_WORKFLOWS,
            context=ml.ML_FORECAST_CONTEXT,
            compute_fn=ml.compute_ml_forecast,
            params=(
                {"name": "as_of", "label": "As-of Date (YYYY-MM-DD)", "type": "date", "default": None, "scope": "global"},
                {"name": "period", "label": "Fiscal Period (e.g. FY27 Q4)", "type": "period", "default": None, "scope": "global"},
            ),
        ),
        BaseEngine(
            name="human_forecast",
            version="v1",
            title="Human Forecast Roll-Up",
            summary=(
                "Arbitrary N-layer human forecast roll-up with configurable weekly cadence, "
                "cascading layer deadlines, manager override tracking, WoW call waterfall, Human-vs-Model variance, "
                "and longitudinal forecast accuracy."
            ),
            when_to_use=(
                "Use to run human forecast roll-ups across arbitrary org layers (Rep -> Manager -> Leader), "
                "track cascading submission deadlines and stale roll-ups, inspect week-over-week call movement "
                "and Human-vs-Model variance, or audit historical forecast accuracy across locked quarters."
            ),
            execution_mode="async_capable",
            config_schema=hf.HUMAN_FORECAST_CONFIG_SCHEMA,
            default_config=hf.HUMAN_FORECAST_DEFAULT_CONFIG,
            outputs_schema=hf.HUMAN_FORECAST_OUTPUTS_SCHEMA,
            default_scenarios=hf.HUMAN_FORECAST_DEFAULT_SCENARIOS,
            default_views=hf.HUMAN_FORECAST_DEFAULT_VIEWS,
            default_workflows=hf.HUMAN_FORECAST_DEFAULT_WORKFLOWS,
            context=hf.HUMAN_FORECAST_CONTEXT,
            compute_fn=hf.compute_human_forecast,
            params=(
                {"name": "as_of", "label": "As-of Date (YYYY-MM-DD)", "type": "date", "default": None, "scope": "global"},
                {"name": "period", "label": "Fiscal Period (e.g. FY27 Q4)", "type": "period", "default": None, "scope": "global"},
                {"name": "cycle_key", "label": "Forecast Cycle Key", "type": "string", "default": None, "scope": "global"},
            ),
        ),
        BaseEngine(
            name="forecast_call",
            version="v1",
            title="Weekly Forecast Call Agent",
            summary=(
                "Composite Weekly Forecast Call orchestrator joining Revenue Pulse, "
                "ml_forecast@v1, human_forecast@v1, and built-in deal inspection signals into a prioritized "
                "agenda queue, deal inspection docket, live call decisions ledger, and 3-phase BYO-token "
                "workflows (Prepare, Run Live, Follow-up & Lock)."
            ),
            when_to_use=(
                "Use to prepare, facilitate live, and follow up on a business's weekly forecast call: "
                "chase overdue/stale roll-ups, inspect the highest-variance leaders and deals first, "
                "record live overrides/verdicts/actions via manage_forecast, and lock the weekly cycle."
            ),
            execution_mode="sync",
            config_schema=fc.FORECAST_CALL_CONFIG_SCHEMA,
            default_config=fc.FORECAST_CALL_DEFAULT_CONFIG,
            outputs_schema=fc.FORECAST_CALL_OUTPUTS_SCHEMA,
            default_scenarios=fc.FORECAST_CALL_DEFAULT_SCENARIOS,
            default_views=fc.FORECAST_CALL_DEFAULT_VIEWS,
            default_workflows=fc.FORECAST_CALL_DEFAULT_WORKFLOWS,
            context=fc.FORECAST_CALL_CONTEXT,
            compute_fn=fc.compute_forecast_call,
            params=(
                {"name": "as_of", "label": "As-of Date (YYYY-MM-DD)", "type": "date", "default": None, "scope": "global"},
                {"name": "period", "label": "Fiscal Period (e.g. FY27 Q4)", "type": "period", "default": None, "scope": "global"},
                {"name": "cycle_key", "label": "Forecast Cycle Key", "type": "string", "default": None, "scope": "global"},
            ),
        ),
    )

    for eng in engines:
        register_base_engine(eng)
    _LOADED = True


def reset_official_engine_loader() -> None:
    global _LOADED
    _LOADED = False
