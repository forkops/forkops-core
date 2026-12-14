"""Uniform official package registry for all 7 Apache-2.0 GTM packages and local L3 engines."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

OFFICIAL_PACKAGE_NAMES: frozenset[str] = frozenset({
    "revenue_pulse",
    "ml_forecast",
    "human_forecast",
    "play_calling",
    "mbr_qbr",
    "forecast_call",
    "territory_design",
})

BASE_ENGINE_NAMES: frozenset[str] = frozenset({
    "ml_forecast",
    "human_forecast",
    "play_calling",
    "mbr_qbr",
    "forecast_call",
    "territory_design",
})


@dataclass(frozen=True)
class BaseEngine:
    name: str
    version: str
    title: str
    summary: str
    when_to_use: str
    execution_mode: str  # "sync" | "async_capable"
    config_schema: dict[str, Any]
    default_config: dict[str, Any]
    outputs_schema: list[dict[str, Any]]
    default_scenarios: list[dict[str, Any]]
    default_views: list[dict[str, Any]]
    default_workflows: list[dict[str, Any]]
    context: dict[str, Any]
    compute_fn: Callable[..., dict[str, Any]]
    params: tuple[dict[str, Any], ...] = ()

    @property
    def citation(self) -> str:
        return f"{self.name}@{self.version}"

    def to_spec(
        self,
        *,
        title: str | None = None,
        summary: str | None = None,
        when_to_use: str | None = None,
        config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        merged_cfg = dict(self.default_config)
        if isinstance(config, Mapping):
            merged_cfg.update(config)
        return {
            "schema_version": 2,
            "title": title or self.title,
            "summary": summary or self.summary,
            "when_to_use": when_to_use or self.when_to_use,
            "extends": self.citation,
            "parent": self.citation,
            "starter_metrics": [],
            "params": [deepcopy(p) for p in self.params],
            "queries": {},
            "config": merged_cfg,
            "scenarios": [deepcopy(s) for s in self.default_scenarios],
            "views": [deepcopy(v) for v in self.default_views],
            "workflows": [deepcopy(w) for w in self.default_workflows],
        }


_ENGINES: dict[str, BaseEngine] = {}


def register_base_engine(engine: BaseEngine) -> BaseEngine:
    _ENGINES[engine.name] = engine
    return engine


def _ensure_loaded() -> None:
    if not _ENGINES:
        from forkops_core.packages.official import register_official_base_engines

        register_official_base_engines()


def get_base_engine(name_or_citation: str | None) -> BaseEngine | None:
    if not isinstance(name_or_citation, str) or not name_or_citation.strip():
        return None
    _ensure_loaded()
    slug = name_or_citation.strip().split("@", 1)[0]
    return _ENGINES.get(slug)


def list_base_engines() -> list[BaseEngine]:
    _ensure_loaded()
    return [_ENGINES[k] for k in sorted(_ENGINES.keys())]


def clear_base_engines() -> None:
    _ENGINES.clear()
    from forkops_core.packages.official import reset_official_engine_loader

    reset_official_engine_loader()
