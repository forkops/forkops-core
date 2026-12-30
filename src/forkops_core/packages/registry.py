"""Dynamic Package & Engine Registry for built-in, entry-point (`forkops.engines`), and local L3 engines."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import inspect
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forkops_core.packages.errors import CompileError, PackageError
from forkops_core.packages.rules import StepContract
from forkops_core.packages.slots import SqlSlotContract

OFFICIAL_PACKAGE_NAMES: frozenset[str] = frozenset({
    "sales_analytics",
    "sales_forecast",
})

BASE_ENGINE_NAMES: frozenset[str] = frozenset({
    "sales_analytics",
    "sales_forecast",
})

ENGINE_ENTRY_POINT_GROUP = "forkops.engines"
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_CLOUD_DEPLOY_MODES = frozenset({"cloud", "hosted", "multi_tenant"})


def is_cloud_mode(*, env: Mapping[str, str] | None = None) -> bool:
    """Return True when runtime environment explicitly indicates hosted/Cloud execution."""
    environ = os.environ if env is None else env
    if str(environ.get("FORKOPS_CLOUD_MODE") or "").strip().lower() in _TRUTHY:
        return True
    if str(environ.get("FORKOPS_HOSTED") or "").strip().lower() in _TRUTHY:
        return True
    deploy_mode = str(
        environ.get("FORKOPS_DEPLOYMENT_MODE") or environ.get("FORKOPS_RUNTIME_MODE") or ""
    ).strip().lower()
    return deploy_mode in _CLOUD_DEPLOY_MODES


def allow_local_engines(
    *,
    cloud_mode: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether self-hosted Tier L3 `engine/*.py` dynamic loading is permitted.

    Always fails closed (`False`) in Cloud mode, even if `FORKOPS_ALLOW_LOCAL_ENGINES=1`.
    On self-hosted deployments, requires explicit `FORKOPS_ALLOW_LOCAL_ENGINES=1` (default off).
    """
    environ = os.environ if env is None else env
    if cloud_mode is True or (cloud_mode is None and is_cloud_mode(env=environ)):
        return False
    raw = str(environ.get("FORKOPS_ALLOW_LOCAL_ENGINES") or "").strip().lower()
    return raw in _TRUTHY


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
    steps: dict[str, StepContract] = field(default_factory=dict)
    slot_contracts: dict[str, SqlSlotContract] = field(default_factory=dict)
    category: str = "analytical_engine"  # "reporting" | "analytical_engine" | "local_l3"
    source: str = "builtin"  # "builtin" | "entry_point" | "local_l3"

    @property
    def citation(self) -> str:
        return f"{self.name}@{self.version}"

    def step_metadata(self) -> dict[str, dict[str, Any]]:
        return {
            name: {
                "name": contract.name,
                "allowed_actions": sorted(contract.allowed_actions),
                "value_type": contract.value_type,
                "min_value": float(contract.min_value) if contract.min_value is not None else None,
                "max_value": float(contract.max_value) if contract.max_value is not None else None,
                "description": contract.description,
            }
            for name, contract in sorted(self.steps.items())
        }

    def slot_metadata(self) -> dict[str, dict[str, Any]]:
        return {
            name: contract.to_metadata()
            for name, contract in sorted(self.slot_contracts.items())
        }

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


def _invoke_engine_compute(
    fn: Callable[..., dict[str, Any]],
    reader: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    """Call an engine `compute_fn`, passing only keyword arguments its signature accepts."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(reader, **kwargs)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    if has_var_kw:
        return fn(reader, **kwargs)
    accepted = {
        k: v
        for k, v in kwargs.items()
        if k in sig.parameters
    }
    return fn(reader, **accepted)


def invoke_base_engine(engine: BaseEngine, reader: Any, **kwargs: Any) -> dict[str, Any]:
    """Uniformly invoke any `BaseEngine` (built-in, entry point, or local L3)."""
    return _invoke_engine_compute(engine.compute_fn, reader, **kwargs)


def load_local_l3_engine(
    pkg_dir: Path | str,
    *,
    cloud_mode: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> BaseEngine:
    """Load a self-hosted Tier L3 package's `engine/*.py` into a `BaseEngine`.

    Strictly gated behind `FORKOPS_ALLOW_LOCAL_ENGINES=1` and fails closed in Cloud mode.
    """
    environ = os.environ if env is None else env
    if cloud_mode is True or (cloud_mode is None and is_cloud_mode(env=environ)):
        raise CompileError(
            "Local Tier L3 Python engines (`engine/*.py`) are disabled in Cloud mode. "
            "Move custom logic into declarative `rules:` and governed SQL `slots:` to run on Cloud."
        )
    if not allow_local_engines(cloud_mode=cloud_mode, env=environ):
        raise CompileError(
            "Local Tier L3 Python engine loading is disabled by default. "
            "Set `FORKOPS_ALLOW_LOCAL_ENGINES=1` on a self-hosted deployment to load `engine/*.py`."
        )

    root = Path(pkg_dir).resolve()
    if not root.is_dir():
        raise CompileError(f"Local L3 package directory does not exist: {root}")

    from forkops_core.packages.compiler import dir_to_spec

    compiled = dir_to_spec(root, validate=True)
    if compiled.name in OFFICIAL_PACKAGE_NAMES:
        raise PackageError(
            f"Local L3 engine cannot shadow reserved official package name '{compiled.name}'"
        )
    engine_dir = (root / "engine").resolve()
    if not engine_dir.is_dir() or not engine_dir.is_relative_to(root):
        raise CompileError(f"Local L3 package '{compiled.name}' is missing an `engine/` directory")

    entry_file = engine_dir / "compute.py"
    if not entry_file.is_file():
        entry_file = engine_dir / "__init__.py"
    if not entry_file.is_file():
        py_files = sorted(engine_dir.glob("*.py"))
        if not py_files:
            raise CompileError(f"Local L3 package '{compiled.name}' has no Python files in `engine/`")
        entry_file = py_files[0]

    resolved_entry = entry_file.resolve()
    if not resolved_entry.is_relative_to(engine_dir):
        raise CompileError(f"Engine file escapes package engine directory: {entry_file}")

    pkg_mod_name = f"forkops_local_l3_{compiled.name}"
    init_file = engine_dir / "__init__.py"
    if resolved_entry != init_file and init_file.is_file():
        pkg_spec = importlib.util.spec_from_file_location(
            pkg_mod_name,
            str(init_file),
            submodule_search_locations=[str(engine_dir)],
        )
        if pkg_spec is not None and pkg_spec.loader is not None:
            pkg_mod = importlib.util.module_from_spec(pkg_spec)
            sys.modules[pkg_mod_name] = pkg_mod
            try:
                pkg_spec.loader.exec_module(pkg_mod)
            except Exception as exc:
                sys.modules.pop(pkg_mod_name, None)
                raise CompileError(f"Error importing local L3 engine package '{compiled.name}': {exc}") from None
        mod_name = f"{pkg_mod_name}.{resolved_entry.stem}"
    else:
        mod_name = pkg_mod_name

    spec_obj = importlib.util.spec_from_file_location(
        mod_name,
        str(resolved_entry),
        submodule_search_locations=[str(engine_dir)] if resolved_entry == init_file else None,
    )
    if spec_obj is None or spec_obj.loader is None:
        raise CompileError(f"Failed to load local L3 module spec from {resolved_entry}")
    module = importlib.util.module_from_spec(spec_obj)
    sys.modules[mod_name] = module
    try:
        spec_obj.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(mod_name, None)
        raise CompileError(f"Error importing local L3 engine '{compiled.name}': {exc}") from None

    # Convention 1: module exposes `ENGINE: BaseEngine`
    raw_engine = getattr(module, "ENGINE", None)
    if isinstance(raw_engine, BaseEngine):
        if raw_engine.name in OFFICIAL_PACKAGE_NAMES:
            raise PackageError(f"Local L3 engine cannot shadow official package '{raw_engine.name}'")
        return BaseEngine(
            **{
                **raw_engine.__dict__,
                "source": "local_l3",
                "category": "local_l3",
            }
        )

    # Convention 2: module exposes `build_engine() -> BaseEngine`
    build_fn = getattr(module, "build_engine", None)
    if callable(build_fn):
        built = build_fn()
        if not isinstance(built, BaseEngine):
            raise CompileError(f"Local L3 engine '{compiled.name}' build_engine() did not return a BaseEngine")
        if built.name in OFFICIAL_PACKAGE_NAMES:
            raise PackageError(f"Local L3 engine cannot shadow official package '{built.name}'")
        return BaseEngine(**{**built.__dict__, "source": "local_l3", "category": "local_l3"})

    # Convention 3: module exposes `compute(reader, ...)` or `compute_<slug>(reader, ...)`
    compute_fn = getattr(module, "compute", None) or getattr(module, f"compute_{compiled.name}", None)
    if not callable(compute_fn):
        raise CompileError(
            f"Local L3 engine '{compiled.name}' ({resolved_entry.name}) must define "
            "`ENGINE` (BaseEngine), `build_engine()`, or `compute(reader, ...)`"
        )

    raw_steps = getattr(module, "STEPS", None) or getattr(module, "STEP_CONTRACTS", None) or {}
    raw_slots = getattr(module, "SLOT_CONTRACTS", None) or {}
    steps = {k: v for k, v in raw_steps.items() if isinstance(v, StepContract)} if isinstance(raw_steps, Mapping) else {}
    slot_contracts = (
        {k: v for k, v in raw_slots.items() if isinstance(v, SqlSlotContract)}
        if isinstance(raw_slots, Mapping)
        else {}
    )
    cfg_schema = getattr(module, "CONFIG_SCHEMA", None)
    outputs_schema = getattr(module, "OUTPUTS_SCHEMA", None)

    return BaseEngine(
        name=compiled.name,
        version=compiled.version,
        title=str(compiled.spec.get("title") or compiled.name),
        summary=str(compiled.spec.get("summary") or f"{compiled.name} local L3 engine"),
        when_to_use=str(compiled.spec.get("when_to_use") or f"Run custom local L3 package {compiled.name}."),
        execution_mode="sync",
        config_schema=dict(cfg_schema) if isinstance(cfg_schema, Mapping) else {"type": "object", "properties": {}},
        default_config=dict(compiled.spec.get("config") or {}),
        outputs_schema=list(outputs_schema) if isinstance(outputs_schema, list) else [],
        default_scenarios=list(compiled.spec.get("scenarios") or []),
        default_views=list(compiled.spec.get("views") or []),
        default_workflows=list(compiled.spec.get("workflows") or []),
        context={},
        compute_fn=compute_fn,
        params=tuple(compiled.spec.get("params") or ()),
        steps=steps,
        slot_contracts=slot_contracts,
        category="local_l3",
        source="local_l3",
    )


class PackageRegistry:
    """Dynamic registry discovering built-in packages, `forkops.engines` entry points, and local L3 engines."""

    def __init__(self) -> None:
        self._engines: dict[str, BaseEngine] = {}
        self._builtins_loaded: bool = False
        self._entry_points_loaded: bool = False

    def register(self, engine: BaseEngine, *, overwrite: bool = True) -> BaseEngine:
        if not isinstance(engine, BaseEngine):
            raise TypeError(f"Expected BaseEngine, got {type(engine).__name__}")
        if not overwrite and engine.name in self._engines:
            return self._engines[engine.name]
        self._engines[engine.name] = engine
        return engine

    def discover_entry_points(
        self,
        *,
        entry_points: Iterable[Any] | None = None,
        force: bool = False,
    ) -> list[BaseEngine]:
        """Discover engines declared under the `forkops.engines` Python entry-point group."""
        if self._entry_points_loaded and not force and entry_points is None:
            return []
        eps = (
            list(entry_points)
            if entry_points is not None
            else list(importlib.metadata.entry_points(group=ENGINE_ENTRY_POINT_GROUP))
        )
        discovered: list[BaseEngine] = []
        for ep in eps:
            loaded = ep.load() if hasattr(ep, "load") else ep
            candidates = loaded() if callable(loaded) else loaded
            if isinstance(candidates, BaseEngine):
                items = [candidates]
            elif isinstance(candidates, Iterable):
                items = [c for c in candidates if isinstance(c, BaseEngine)]
            else:
                continue
            for eng in items:
                if eng.name in OFFICIAL_PACKAGE_NAMES and eng.name in self._engines:
                    continue
                tagged = (
                    eng
                    if eng.source == "entry_point"
                    else BaseEngine(**{**eng.__dict__, "source": "entry_point"})
                )
                self.register(tagged, overwrite=False)
                discovered.append(tagged)
        if entry_points is None:
            self._entry_points_loaded = True
        return discovered

    def register_local_l3(
        self,
        pkg_dir: Path | str,
        *,
        cloud_mode: bool | None = None,
        env: Mapping[str, str] | None = None,
    ) -> BaseEngine:
        """Load and register a single self-hosted Tier L3 package directory."""
        eng = load_local_l3_engine(pkg_dir, cloud_mode=cloud_mode, env=env)
        return self.register(eng, overwrite=True)

    def discover_local_l3_dir(
        self,
        packages_root: Path | str,
        *,
        cloud_mode: bool | None = None,
        env: Mapping[str, str] | None = None,
    ) -> list[BaseEngine]:
        """Scan a directory of self-hosted packages and register every Tier L3 package found."""
        environ = os.environ if env is None else env
        if not allow_local_engines(cloud_mode=cloud_mode, env=environ):
            return []
        root = Path(packages_root).resolve()
        if not root.is_dir():
            return []
        loaded: list[BaseEngine] = []
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            if (child / "forkops.yaml").is_file() and (child / "engine").is_dir():
                if child.name in OFFICIAL_PACKAGE_NAMES:
                    continue
                loaded.append(self.register_local_l3(child, cloud_mode=cloud_mode, env=environ))
        return loaded

    def ensure_loaded(self) -> None:
        if not self._builtins_loaded:
            self._builtins_loaded = True
            from forkops_core.packages.official import register_official_base_engines

            register_official_base_engines(registry=self)
        if not self._entry_points_loaded:
            self.discover_entry_points()
        local_root = str(os.environ.get("FORKOPS_LOCAL_PACKAGES_DIR") or "").strip()
        if local_root and allow_local_engines():
            self.discover_local_l3_dir(local_root)

    def get(self, name_or_citation: str | None) -> BaseEngine | None:
        if not isinstance(name_or_citation, str) or not name_or_citation.strip():
            return None
        self.ensure_loaded()
        slug = name_or_citation.strip().split("@", 1)[0]
        return self._engines.get(slug)

    def list(self) -> list[BaseEngine]:
        self.ensure_loaded()
        return [self._engines[k] for k in sorted(self._engines.keys())]

    def clear(self) -> None:
        self._engines.clear()
        self._builtins_loaded = False
        self._entry_points_loaded = False
        from forkops_core.packages.official import reset_official_engine_loader

        reset_official_engine_loader()


default_registry = PackageRegistry()


def register_base_engine(engine: BaseEngine) -> BaseEngine:
    return default_registry.register(engine)


def get_base_engine(name_or_citation: str | None) -> BaseEngine | None:
    return default_registry.get(name_or_citation)


def list_base_engines() -> list[BaseEngine]:
    return default_registry.list()


def clear_base_engines() -> None:
    default_registry.clear()


def discover_engines(
    *,
    entry_points: Iterable[Any] | None = None,
    force: bool = False,
) -> list[BaseEngine]:
    return default_registry.discover_entry_points(entry_points=entry_points, force=force)
