"""Wheel-safe and dev-checkout-safe loader & registrar for Official ForkOps Packages."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Mapping
from types import ModuleType
from typing import Any

import yaml

from forkops_core.packages.pulse_config import (
    REVENUE_PULSE_CONFIG_SCHEMA,
    REVENUE_PULSE_DEFAULT_CONFIG,
)
from forkops_core.packages.registry import (
    BaseEngine,
    PackageRegistry,
    default_registry,
)
from forkops_core.packages.rules import (
    SALES_ANALYTICS_STEP_CONTRACTS,
    SALES_FORECAST_STEP_CONTRACTS,
)
from forkops_core.packages.slots import (
    SALES_ANALYTICS_SLOT_CONTRACTS,
    SALES_FORECAST_SLOT_CONTRACTS,
    slot_results_to_legacy_hook_results,
)
from forkops_core.paths import builtin_packages_dir

_LOADED = False

SALES_ANALYTICS_OUTPUTS_SCHEMA: list[dict[str, Any]] = [
    {"id": "quota_pacing", "title": "Quota Pacing", "description": "Period bookings attainment vs. elapsed plan."},
    {"id": "historical_pacing", "title": "Historical Pacing", "description": "Trailing quarter cumulative bookings pacing."},
    {"id": "pipeline_movement", "title": "Pipeline Movement", "description": "What-Moved open pipeline bridge."},
    {"id": "coverage_vs_stlq", "title": "Coverage vs STLQ", "description": "Open pipeline coverage vs. same-time-last-quarter."},
    {"id": "sales_trends", "title": "Sales Trends", "description": "Median cycle days and deal size across trailing quarters."},
    {"id": "where_we_win", "title": "Where We Win", "description": "Dimensional win-rate breakdown with n >= 5 floors."},
    {"id": "forward_coverage", "title": "Q+1 Forward Coverage", "description": "Dynamic Q+1 coverage bridge and horizon curve."},
]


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


def _read_builtin_manifest(slug: str) -> dict[str, Any]:
    path = builtin_packages_dir() / slug / "forkops.yaml"
    if not path.is_file():
        return {}
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def _read_builtin_views(slug: str) -> list[dict[str, Any]]:
    vdir = builtin_packages_dir() / slug / "views"
    if not vdir.is_dir():
        return []
    views: list[dict[str, Any]] = []
    for vf in sorted(vdir.glob("*.yaml")):
        raw = yaml.safe_load(vf.read_text(encoding="utf-8"))
        if isinstance(raw, Mapping):
            v = dict(raw)
            v.setdefault("id", vf.stem)
            views.append(v)
    return views


def _compute_sales_analytics(
    reader: Any,
    *,
    config: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    row_scope: Mapping[str, str] | None = None,
    as_of: str | None = None,
    sql_hook_results: Mapping[str, Any] | None = None,
    slot_results: Mapping[str, Any] | None = None,
    rules: Any = None,
    package_rules: Any = None,
    package_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Uniform `BaseEngine.compute_fn` entrypoint wrapping `sales_analytics` `run_revenue_pulse`."""
    rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")
    params_map = dict(params or {})
    quarter = params_map.get("period") or params_map.get("quarter")
    compare = str(params_map.get("compare") or "quarter")
    if compare not in {"month", "quarter", "year"}:
        compare = "quarter"

    eff_config: dict[str, Any] = dict(config or {})
    eff_hooks: dict[str, Any] = dict(sql_hook_results or {})
    if slot_results and not eff_hooks:
        projected_hooks, cfg_ov = slot_results_to_legacy_hook_results(slot_results)
        eff_hooks.update(projected_hooks)
        for hk, hv in cfg_ov.items():
            if isinstance(hv, Mapping) and isinstance(eff_config.get(hk), Mapping):
                eff_config[hk] = {**eff_config[hk], **hv}
            else:
                eff_config[hk] = hv

    effective_pkg_rules = (
        list(package_rules)
        if package_rules is not None
        else (list(rules) if rules is not None else [])
    )
    res = rp_adapter.run_revenue_pulse(
        reader,
        quarter=str(quarter) if quarter else None,
        as_of=as_of or params_map.get("as_of"),
        compare=compare,
        config=eff_config or None,
        sql_hook_results=eff_hooks or None,
        package_rules=effective_pkg_rules or None,
        package_overrides=package_overrides,
    )
    headline = None
    for out in res.get("outputs") or ():
        data = out.get("data") if isinstance(out, Mapping) else None
        if isinstance(data, Mapping):
            for key in ("headline", "summary", "verdict"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    headline = val.strip()[:220]
                    break
        if headline:
            break
    if not headline:
        headline = f"Sales Analytics ({res.get('citation') or 'sales_analytics@v1'}) computed cleanly."
    res["headline"] = headline
    return res


def register_official_base_engines(
    *,
    force: bool = False,
    registry: PackageRegistry | None = None,
) -> None:
    """Register BOTH official packages (`sales_analytics@v1` & `sales_forecast@v1`) uniformly."""
    global _LOADED
    target = registry or default_registry
    if _LOADED and not force and registry is None:
        return

    # 1. Official Package #1: sales_analytics@v1 (manifest-driven + unified BaseEngine)
    sa_manifest = _read_builtin_manifest("sales_analytics")
    rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")
    target.register(
        BaseEngine(
            name="sales_analytics",
            version=str(sa_manifest.get("version") or "v1"),
            title=str(sa_manifest.get("title") or "Sales Analytics"),
            summary=str(
                sa_manifest.get("summary")
                or "Historical bookings pacing, pipeline movement, and where-we-win diagnostics need only HubSpot."
            ),
            when_to_use=str(
                sa_manifest.get("when_to_use")
                or "Default executive sales analytics dashboard for bookings pacing, pipeline movement, and where-we-win."
            ),
            execution_mode=str(sa_manifest.get("execution_mode") or "sync"),
            config_schema=REVENUE_PULSE_CONFIG_SCHEMA,
            default_config=REVENUE_PULSE_DEFAULT_CONFIG,
            outputs_schema=SALES_ANALYTICS_OUTPUTS_SCHEMA,
            default_scenarios=[],
            default_views=_read_builtin_views("sales_analytics"),
            default_workflows=[],
            context=rp_adapter.load_package_context(),
            compute_fn=_compute_sales_analytics,
            params=(),
            steps=SALES_ANALYTICS_STEP_CONTRACTS,
            slot_contracts=SALES_ANALYTICS_SLOT_CONTRACTS,
            category="reporting",
            source="builtin",
        )
    )

    # 2. Official Package #2: sales_forecast@v1
    sf_manifest = _read_builtin_manifest("sales_forecast")
    sf = import_official_engine("sales_forecast")
    sf_steps = getattr(sf, "SALES_FORECAST_STEP_CONTRACTS", SALES_FORECAST_STEP_CONTRACTS)
    sf_slots = getattr(sf, "SALES_FORECAST_SLOT_CONTRACTS", SALES_FORECAST_SLOT_CONTRACTS)
    target.register(
        BaseEngine(
            name="sales_forecast",
            version=str(sf_manifest.get("version") or "v1"),
            title=str(sf_manifest.get("title") or "Sales Forecast"),
            summary=str(
                sf_manifest.get("summary")
                or (
                    "Unified Sales Forecast joining arbitrary N-layer human forecast roll-ups, cascading "
                    "cadence deadlines, Empirical Bayes stage+slip quarter-end landing distributions "
                    "(P10/P50/P90 + create-and-close composite), bitemporal What-Moved pipeline movement, "
                    "prioritized deal inspection docket, live decisions ledger, and trailing accuracy."
                )
            ),
            when_to_use=str(
                sf_manifest.get("when_to_use")
                or (
                    "Use for weekly sales forecasting, submitting or reviewing N-layer team calls, "
                    "inspecting Empirical Bayes P10/P50/P90 landing ranges and model backtests, "
                    "running live forecast calls, chasing overdue/stale roll-ups, recording deal verdicts "
                    "and follow-up actions via manage_forecast, and locking weekly forecast cycles."
                )
            ),
            execution_mode=str(sf_manifest.get("execution_mode") or "sync"),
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
            steps=sf_steps,
            slot_contracts=sf_slots,
            category="analytical_engine",
            source="builtin",
        )
    )
    if registry is None:
        _LOADED = True


def reset_official_engine_loader() -> None:
    global _LOADED
    _LOADED = False
