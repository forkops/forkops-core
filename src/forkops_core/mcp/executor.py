"""Unified Package v2 execution engine for both Official Packages and workspace forks.

Supports both interactive SEP-1865 MCP App rendering (`include_ui=True`, gzip+base64
`_meta.package_v2_payload`) and compact headless JSON (`include_ui=False`, `<= 120 KB`)
with 100% numeric & contract parity.
"""

from __future__ import annotations

import base64
import gzip
import json
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from contextvars import ContextVar
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from time import perf_counter
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from forkops_core.db.reader import QueryError, Reader
from forkops_core.db.sql_query import execute_datasets
from forkops_core.mcp import app_shell, geo_packs, sync_refresh
from forkops_core.mcp.revenue_presentation import dashboard_builder
from forkops_core.mcp.untrusted import UNTRUSTED_DATA_NOTICE, attach_untrusted_boundary
from forkops_core.packages import base_datasets, slots
from forkops_core.packages.access import AccessDeniedError, PackageAccessStore, validate_row_scope
from forkops_core.packages.compiler import classify_package_tier, compute_spec_sha256, dir_to_spec
from forkops_core.packages.engine_helpers import load_engine_rulebook
from forkops_core.packages.errors import PackageError, package_name
from forkops_core.packages.overrides import build_run_lineage
from forkops_core.packages.registry import (
    OFFICIAL_PACKAGE_NAMES,
    allow_local_engines,
    get_base_engine,
    invoke_base_engine,
    list_base_engines,
)
from forkops_core.packages.schema import (
    all_spec_queries,
    materialize_default_pulse_view,
    validate_spec,
    view_mode,
)
from forkops_core.packages.store import PackageStore
from forkops_core.packages.theme import resolve_theme
from forkops_core.paths import builtin_packages_dir
from forkops_core.protocols.auth import ActorContext
from forkops_core.time import canonicalize_timezone, local_date, utcnow, validate_fy_start_month

HEADLESS_MAX_BYTES = 120_000
NARRATIVE_MAX_BYTES = 16_000
MAX_DEALS_INDEX = 2_000

# Bound to "http" inside CoreHttpMiddleware so FORKOPS_ALLOW_CUSTOM_VIEW_JS defaults
# to False in HTTP / OIDC deployments and True in local single-user stdio dev (F-04).
transport_mode_var: ContextVar[str] = ContextVar("forkops_transport_mode", default="stdio")


def allow_custom_view_js(
    *,
    transport: str | None = None,
    auth_mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether user-authored custom view JS is permitted on this server (F-04).

    Precedence:
    1. Explicit ``FORKOPS_ALLOW_CUSTOM_VIEW_JS`` env var (true/1/yes/on vs false/0/no/off;
       unrecognized values fail closed to False).
    2. Otherwise: False in HTTP or OIDC deployments; True in local single-user stdio dev.
    """
    environ = os.environ if env is None else env
    raw_flag = environ.get("FORKOPS_ALLOW_CUSTOM_VIEW_JS")
    if raw_flag is not None and raw_flag.strip() != "":
        norm = raw_flag.strip().lower()
        if norm in {"1", "true", "yes", "on"}:
            return True
        if norm in {"0", "false", "no", "off"}:
            return False
        return False

    eff_auth = (auth_mode if auth_mode is not None else environ.get("FORKOPS_AUTH_MODE") or "").strip().lower()
    if eff_auth == "oidc":
        return False
    eff_transport = (transport if transport is not None else transport_mode_var.get() or "stdio").strip().lower()
    if eff_transport == "http":
        return False
    return True


def _sanitize_views_for_js_policy(
    views: Sequence[Mapping[str, Any]],
    *,
    custom_js_allowed: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Serialize views for the MCP App payload, stripping user-authored custom JS when disabled."""
    rendered_views: list[dict[str, Any]] = []
    any_js_stripped = False
    for v in views:
        mode = view_mode(v)
        raw_js = "" if mode == "editorial" else str(v.get("js") or "")
        effective_js = raw_js
        view_js_disabled = False
        if not custom_js_allowed and raw_js.strip():
            effective_js = ""
            view_js_disabled = True
            any_js_stripped = True
        view_copy: dict[str, Any] = {
            **v,
            "mode": mode,
            "html": str(v.get("html") or ""),
            "css": str(v.get("css") or ""),
            "js": effective_js,
        }
        if isinstance(v.get("blocks"), list):
            clean_blocks: list[Any] = []
            for blk in v["blocks"]:
                if isinstance(blk, Mapping) and blk.get("kind") == "custom_sandbox":
                    blk_js = str(blk.get("js") or "")
                    if not custom_js_allowed and blk_js.strip():
                        clean_blocks.append({**blk, "js": "", "custom_view_js_disabled": True})
                        any_js_stripped = True
                    else:
                        clean_blocks.append(dict(blk))
                else:
                    clean_blocks.append(blk)
            view_copy["blocks"] = clean_blocks
        if view_js_disabled:
            view_copy["custom_view_js_disabled"] = True
        rendered_views.append(view_copy)
    return rendered_views, any_js_stripped


@runtime_checkable
class VisualAuditClient(Protocol):
    """Optional visual rendering verifier seam (`None` by default in Core; Cloud injects renderer)."""

    def audit_package_html(
        self,
        *,
        package_name: str,
        html: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]: ...


def json_safe(value: Any) -> Any:
    """Deterministically normalize Decimals, dates, datetimes, and UUIDs for JSON."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(v) for v in value]
    return str(value)


def pack_package_v2_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Encode a Package v2 payload as `gzip+base64` matching `ui/package-v2-payload.js`."""
    raw_bytes = json.dumps(json_safe(payload), separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    encoded = base64.b64encode(gzip.compress(raw_bytes, compresslevel=6)).decode("ascii")
    return {
        "encoding": "gzip+base64",
        "data": encoded,
    }


@lru_cache(maxsize=8)
def _load_official_spec_cached(slug: str) -> dict[str, Any]:
    pkg_dir = builtin_packages_dir() / slug
    if not pkg_dir.is_dir():
        raise PackageError(f"Official package directory not found for {slug!r}")
    compiled = dir_to_spec(pkg_dir, validate=True)
    spec = deepcopy(compiled.spec)
    # Attach default_views/workflows/scenarios from BaseEngine when manifest delegates to engine defaults.
    eng = get_base_engine(slug)
    if eng is not None:
        if not spec.get("views") and eng.default_views:
            spec["views"] = deepcopy(eng.default_views)
        if not spec.get("workflows") and eng.default_workflows:
            spec["workflows"] = deepcopy(eng.default_workflows)
        if not spec.get("scenarios") and eng.default_scenarios:
            spec["scenarios"] = deepcopy(eng.default_scenarios)
        if not spec.get("config") and eng.default_config:
            spec["config"] = deepcopy(eng.default_config)
    return spec


def load_official_spec(slug: str) -> dict[str, Any]:
    """Load and compile an official package's canonical Git directory into a PackageV2 spec."""
    return deepcopy(_load_official_spec_cached(slug))


def resolve_package_record(
    reader: Reader,
    pkg_name: str,
    *,
    version: str | None = None,
    draft: bool = False,
) -> dict[str, Any]:
    """Resolve an official package or accessible workspace fork into a normalized execution record."""
    slug = package_name(pkg_name)
    actor: ActorContext = reader.actor

    # 1. Official built-in package
    if slug in OFFICIAL_PACKAGE_NAMES:
        if draft:
            raise PackageError(
                f"Official package '{slug}' is immutable. Fork it first with fork_package or patch_package."
            )
        spec = load_official_spec(slug)
        return {
            "name": slug,
            "version": "v1",
            "citation": f"{slug}@v1",
            "parent": None,
            "extends": spec.get("extends"),
            "is_official": True,
            "is_draft": False,
            "draft_info": None,
            "spec": spec,
            "role": actor.actor_role,
            "effective_row_scope": validate_row_scope(actor.row_scope),
            "pinned_version": bool(version and version != "v1"),
        }

    # 1b. Dynamically registered engine (Python entry point `forkops.engines` or self-hosted Tier L3)
    dyn_eng = get_base_engine(slug)
    if dyn_eng is not None:
        if dyn_eng.source == "local_l3" and not allow_local_engines():
            raise PackageError(
                f"Local Tier L3 engine '{slug}' is disabled (requires self-hosted FORKOPS_ALLOW_LOCAL_ENGINES=1)."
            )
        if draft:
            raise PackageError(
                f"Registered engine package '{slug}' does not support private drafts directly."
            )
        spec = dyn_eng.to_spec()
        return {
            "name": dyn_eng.name,
            "version": dyn_eng.version,
            "citation": dyn_eng.citation,
            "parent": None,
            "extends": dyn_eng.citation,
            "is_official": False,
            "is_draft": False,
            "draft_info": None,
            "spec": spec,
            "role": actor.actor_role,
            "effective_row_scope": validate_row_scope(actor.row_scope),
            "pinned_version": bool(version and version != dyn_eng.version),
        }

    # 2. Workspace fork stored in PostgreSQL
    if getattr(reader, "conn", None) is None:
        raise PackageError(
            f"Unknown package '{slug}'. Available official packages: {', '.join(sorted(OFFICIAL_PACKAGE_NAMES))}."
        )

    access = PackageAccessStore(reader.conn, reader.team_id)
    if not access.can_view_package(package_name=slug, actor=actor):
        raise AccessDeniedError(f"You do not have access to workspace package '{slug}'.")

    store = PackageStore(reader.conn, reader.team_id)
    effective_scope = access.get_effective_row_scope(package_name=slug, actor=actor)

    if draft:
        if actor.actor_role != "owner":
            raise AccessDeniedError("Only workspace owners can run private package drafts.")
        actor_key = actor.actor_email or str(actor.actor_user_id or "owner")
        draft_row = store.get_draft(slug, updated_by=actor_key)
        if draft_row is None:
            raise PackageError(f"No pending draft exists for package '{slug}'.")
        spec = validate_spec(dict(draft_row["definition"]))
        base_ver = str(draft_row.get("base_version") or "v1")
        return {
            "name": slug,
            "version": base_ver,
            "citation": f"{slug}@{base_ver} (draft)",
            "parent": spec.get("extends") or spec.get("parent"),
            "extends": spec.get("extends"),
            "is_official": False,
            "is_draft": True,
            "draft_info": {
                "is_draft": True,
                "base_version": base_ver,
                "updated_at": json_safe(draft_row.get("updated_at")),
            },
            "spec": spec,
            "role": "owner",
            "effective_row_scope": effective_scope,
            "pinned_version": False,
        }

    row = store.get_version(slug, version)
    if row is None:
        raise PackageError(
            f"Package '{slug}'" + (f"@{version}" if version else "") + " was not found in this workspace."
        )
    spec = validate_spec(dict(row["definition"]))
    ver = str(row["version"])
    active_ver = str(row.get("active_version") or ver)
    title = str(row.get("display_title") or row.get("title") or spec.get("title") or slug)
    spec["title"] = title
    return {
        "name": slug,
        "version": ver,
        "active_version": active_ver,
        "citation": f"{slug}@{ver}",
        "parent": spec.get("extends") or spec.get("parent"),
        "extends": spec.get("extends"),
        "is_official": False,
        "is_draft": False,
        "draft_info": None,
        "spec": spec,
        "overrides": row.get("overrides"),
        "role": actor.actor_role,
        "effective_row_scope": effective_scope,
        "pinned_version": bool(version is not None and version != active_ver),
    }


def list_workspace_and_official_packages(reader: Reader) -> list[dict[str, Any]]:
    """List registered official/plugin/local engines plus accessible workspace forks."""
    items: list[dict[str, Any]] = []
    registered_names: set[str] = set()

    # 1. Uniformly list all registered engines (`sales_analytics`, `sales_forecast`, entry points, local L3)
    for eng in list_base_engines():
        if eng.source == "local_l3" and not allow_local_engines():
            continue
        registered_names.add(eng.name)
        is_builtin = eng.name in OFFICIAL_PACKAGE_NAMES
        if is_builtin:
            raw_spec = load_official_spec(eng.name)
            views_list = raw_spec.get("views") or eng.default_views
            title_val = str(raw_spec.get("title") or eng.title)
            summary_val = str(raw_spec.get("summary") or eng.summary)
            wtu_val = str(raw_spec.get("when_to_use") or eng.when_to_use)
        else:
            views_list = eng.default_views
            title_val = eng.title
            summary_val = eng.summary
            wtu_val = eng.when_to_use
        items.append(
            {
                "name": eng.name,
                "version": eng.version,
                "active_version": eng.version,
                "citation": eng.citation,
                "title": title_val,
                "summary": summary_val,
                "when_to_use": wtu_val,
                "source": "repo" if is_builtin else eng.source,
                "schema_version": 2,
                "extends": None,
                "execution_mode": eng.execution_mode,
                "tool": "run_package",
                "role": reader.actor_role,
                "views": [
                    {"id": v["id"], "title": v["title"]}
                    for v in views_list
                    if isinstance(v, Mapping) and v.get("id")
                ],
            }
        )

    # 2. Workspace forks (when Postgres-backed)
    if getattr(reader, "conn", None) is not None:
        store = PackageStore(reader.conn, reader.team_id)
        access = PackageAccessStore(reader.conn, reader.team_id)
        for row in store.list_packages(include_definition=True):
            slug = str(row["package_name"])
            if slug in OFFICIAL_PACKAGE_NAMES or slug in registered_names:
                continue
            if not access.can_view_package(package_name=slug, actor=reader.actor):
                continue
            raw_def = row.get("definition")
            if raw_def is None:
                ver_row = store.get_version(slug, row["active_version"])
                raw_def = (ver_row or {}).get("definition")
            spec = dict(raw_def or {})
            th = spec.get("theme") if isinstance(spec.get("theme"), Mapping) else None
            items.append(
                {
                    "name": slug,
                    "version": str(row["active_version"]),
                    "active_version": str(row["active_version"]),
                    "citation": f"{slug}@{row['active_version']}",
                    "title": str(row["title"] or slug),
                    "summary": str(spec.get("summary") or ""),
                    "when_to_use": str(spec.get("when_to_use") or ""),
                    "source": "workspace",
                    "schema_version": 2,
                    "extends": row.get("extends"),
                    "is_workspace_default": bool(row.get("is_workspace_default")),
                    "updated_at": json_safe(row.get("updated_at")),
                    "tool": "run_package",
                    "role": reader.actor_role,
                    "theme_summary": (
                        {
                            "preset": th.get("preset", "forkops"),
                            "accent": (th.get("colors") or {}).get("accent") if isinstance(th.get("colors"), Mapping) else None,
                            "has_logo": bool(th.get("logo_data_uri")),
                        }
                        if th
                        else None
                    ),
                    "views": [
                        {"id": v["id"], "title": v["title"]}
                        for v in spec.get("views", [])
                        if isinstance(v, Mapping) and v.get("id")
                    ],
                }
            )
    return items


def _build_deals_index(reader: Reader, row_scope: Mapping[str, str]) -> tuple[dict[str, dict[str, Any]], int, bool]:
    """Build compact `deals_by_id` dictionary for Source Deals drawer drilldowns.

    Applies row-scope predicates identically to SQL `forkops_query.v_deals` and
    `filter_deal_for_engine` (F-24): trimmed lower `owner_email`, trimmed lower
    `d.segment`, and trimmed `pipeline_id` defaulting empty/NULL to `'default'`.
    """
    deals = reader.rows("deals")
    state = reader.sync_state_map()
    portal_id = state.get("hubspot.portal_id")
    owner_filter = str(row_scope.get("owner_email") or "").strip().lower()
    pipe_filter = str(row_scope.get("pipeline_id") or "").strip()
    seg_filter = str(row_scope.get("segment") or "").strip().lower()

    filtered: list[dict[str, Any]] = []
    for d in deals:
        if owner_filter and str(d.get("owner_email") or "").strip().lower() != owner_filter:
            continue
        if pipe_filter and (str(d.get("pipeline_id") or "").strip() or "default") != pipe_filter:
            continue
        if seg_filter and str(d.get("segment") or "").strip().lower() != seg_filter:
            continue
        filtered.append(d)

    total = len(filtered)
    truncated = total > MAX_DEALS_INDEX
    index: dict[str, dict[str, Any]] = {}
    for d in filtered[:MAX_DEALS_INDEX]:
        hid = str(d.get("hubspot_id") or "")
        if not hid:
            continue
        entry: dict[str, Any] = {
            "id": hid,
            "name": str(d.get("name") or d.get("dealname") or f"Deal {hid}"),
            "amount": json_safe(d.get("calibrated_amount") if d.get("calibrated_amount") is not None else d.get("amount")),
            "stage": str(d.get("stage_label") or d.get("dealstage") or d.get("stage") or ""),
            "closedate": json_safe(d.get("closedate")),
            "owner": str(d.get("owner_email") or ""),
            "pipeline_id": str(d.get("pipeline_id") or ""),
        }
        if portal_id and hid.isdigit():
            entry["url"] = f"https://app.hubspot.com/contacts/{portal_id}/record/0-3/{hid}"
        index[hid] = entry
    return index, total, truncated


def _are_stock_views_modified(
    rec: Mapping[str, Any],
    engine_target: str,
    views: Sequence[Mapping[str, Any]],
) -> bool:
    """Return True when a fork or draft customizes any stock view's blocks, layout, title, or code."""
    if rec.get("is_official") and not rec.get("is_draft"):
        return False
    if engine_target not in OFFICIAL_PACKAGE_NAMES:
        return False
    try:
        base_views = load_official_spec(engine_target).get("views") or []
    except Exception:
        return False

    def _sig(vlist: Sequence[Mapping[str, Any]]) -> list[tuple[Any, ...]]:
        return [
            (
                str(v.get("id") or ""),
                str(v.get("title") or ""),
                view_mode(v),
                json.dumps(v.get("blocks") or [], sort_keys=True, default=str),
                str(v.get("html") or ""),
                str(v.get("css") or ""),
                str(v.get("js") or ""),
            )
            for v in vlist
            if isinstance(v, Mapping)
        ]

    return _sig(views) != _sig(base_views)


def _resolve_active_scenario(
    spec: Mapping[str, Any],
    scenario_id: str | None,
) -> tuple[str | None, dict[str, Any]]:
    base_cfg = deepcopy(dict(spec.get("config") or {}))
    if not scenario_id:
        return None, base_cfg
    clean = scenario_id.strip()
    for sc in spec.get("scenarios") or []:
        if isinstance(sc, Mapping) and sc.get("id") == clean:
            overrides = sc.get("config_overrides") or sc.get("config") or {}
            if isinstance(overrides, Mapping):
                for k, v in overrides.items():
                    if isinstance(v, Mapping) and isinstance(base_cfg.get(k), Mapping):
                        base_cfg[k] = {**base_cfg[k], **v}
                    else:
                        base_cfg[k] = deepcopy(v)
            return clean, base_cfg
    raise PackageError(f"Unknown scenario '{clean}' for package '{spec.get('title', 'package')}'.")


def _default_revenue_pulse_views(spec: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Build the default 3-card composable Sales Analytics view (`story`, `kpis`, `pacing`, `pipeline_movement`, `where_we_win`)."""
    return [materialize_default_pulse_view(spec or {})]


def _extract_headline(package_slug: str, outputs: Sequence[Mapping[str, Any]], title: str) -> str:
    for out in outputs:
        data = out.get("data")
        if isinstance(data, Mapping):
            for key in ("headline", "summary", "verdict"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()[:220]
    return f"{title} ({package_slug}) computed cleanly."


def _engine_outputs_to_datasets(
    base_engine: Any,
    engine_outputs: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Expose base-engine outputs (sales_forecast) as Tier-1 block datasets."""
    by_id: dict[str, dict[str, Any]] = {}
    schema_by_id = {
        str(o["id"]): o
        for o in (getattr(base_engine, "outputs_schema", None) or ())
        if isinstance(o, Mapping) and o.get("id")
    }
    for out in engine_outputs:
        if not isinstance(out, Mapping) or not out.get("id"):
            continue
        oid = str(out["id"])
        cols = list(out.get("columns") or [])
        schema_entry = schema_by_id.get(oid) or {}
        col_type_map = dict(
            zip(schema_entry.get("columns") or (), schema_entry.get("column_types") or (), strict=False)
        )
        rows = list(out.get("rows") or [])
        by_id[oid] = {
            "columns": cols,
            "column_types": [col_type_map.get(c, "text") for c in cols],
            "rows": rows,
            "row_count": int(out.get("row_count") if out.get("row_count") is not None else len(rows)),
            "truncated": False,
            "lineage_col": "hubspot_id" if "hubspot_id" in cols else None,
        }
    for oid, schema_entry in schema_by_id.items():
        if oid not in by_id:
            cols = list(schema_entry.get("columns") or [])
            col_types = list(schema_entry.get("column_types") or ["text"] * len(cols))
            by_id[oid] = {
                "columns": cols,
                "column_types": col_types,
                "rows": [],
                "row_count": 0,
                "truncated": False,
                "lineage_col": "hubspot_id" if "hubspot_id" in cols else None,
            }
    return by_id


def _collect_requested_native_metrics(spec: Mapping[str, Any], views: Sequence[Mapping[str, Any]]) -> tuple[list[str], bool]:
    """Return `(requested_starter_metrics, needs_native_overview)` for Sales Analytics & forks."""
    metrics: list[str] = []
    needs_overview = False
    for m in spec.get("starter_metrics") or ():
        if isinstance(m, str) and m and m not in metrics:
            metrics.append(m)
    for v in views:
        if not isinstance(v, Mapping):
            continue
        for blk in v.get("blocks") or ():
            if not isinstance(blk, Mapping) or blk.get("hidden") is True:
                continue
            kind = blk.get("kind")
            if kind in {"native_story", "native_kpi_strip"}:
                needs_overview = True
            elif kind == "native_card":
                raw_id = str(blk.get("card") or blk.get("metric") or "").strip()
                mid = raw_id[len("sales_analytics:"):] if raw_id.startswith("sales_analytics:") else raw_id
                if mid and mid not in metrics:
                    metrics.append(mid)
            ds_ref = blk.get("dataset")
            if isinstance(ds_ref, str) and ds_ref.startswith("base:"):
                mid = ds_ref[5:]
                if mid and mid not in metrics:
                    metrics.append(mid)
    return metrics, needs_overview


def _resolve_pipeline_label(reader: Reader, pipeline_id: str | None) -> str:
    pid = str(pipeline_id or "").strip()
    try:
        for st in reader.rows("pipeline_stages"):
            if (not pid or str(st.get("pipeline_id") or "") == pid) and st.get("pipeline_label"):
                return str(st["pipeline_label"])
    except Exception:
        pass
    if bool(getattr(getattr(reader, "actor", None), "is_demo", False)):
        return "FairHarbor Sales"
    return pid or "Default Pipeline"


def _strip_heavy_lineage(obj: Any, *, max_list: int = 30) -> Any:
    """Compact raw deal-level lineage & chart series arrays inside model-facing structuredContent while keeping all metrics."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in {
                "lineage",
                "lineage_by_rep",
                "open_lineage",
                "won_lineage",
                "lost_lineage",
                "deals",
                "deal_ids",
                "open_deal_ids",
                "won_deal_ids",
                "lost_deal_ids",
                "series",
                "points",
                "quarterly",
                "weekly_schedule",
                "f_win_summary",
            } and isinstance(v, (list, dict)):
                out[f"{k}_count"] = len(v)
                continue
            out[k] = _strip_heavy_lineage(v, max_list=max_list)
        return out
    if isinstance(obj, list):
        trimmed_items = obj[:max_list]
        return [_strip_heavy_lineage(item, max_list=max_list) for item in trimmed_items]
    return obj


_WATERFALL_OUTPUT_IDS: frozenset[str] = frozenset({
    "revenue_bridge",
    "call_movement_summary",
    "wow_waterfall",
})


def _trim_waterfall_rows(rows: Sequence[Any], *, max_rows: int) -> list[Any]:
    """Preserve start, closed_won/closed_lost, and end/total cap rows when compacting waterfall bridges."""
    items = list(rows)
    if len(items) <= max_rows:
        return items
    keep_idx: set[int] = {0, len(items) - 1}
    for i, r in enumerate(items):
        if isinstance(r, Mapping):
            sid = str(r.get("step_id") or "").lower()
            stype = str(r.get("step_type") or "").lower()
            if stype in {"start", "total", "end"} or sid in {
                "start_open", "starting_open", "closed_won", "closed_lost", "end_open", "ending_open"
            }:
                keep_idx.add(i)
    for i in range(len(items)):
        if len(keep_idx) >= max_rows:
            break
        keep_idx.add(i)
    return [items[i] for i in sorted(keep_idx)]


def _resolve_sql_slots_and_hooks(
    spec: Mapping[str, Any],
    config: Mapping[str, Any] | None,
    *,
    extends: str | None,
    sql_datasets: Mapping[str, Mapping[str, Any]],
    slot_contracts: Mapping[str, slots.SqlSlotContract] | None = None,
) -> tuple[dict[str, slots.SlotExecutionResult], dict[str, Any], dict[str, Any]]:
    """Resolve engine-declared SQL slots (`slots.py`) and legacy `config_hooks` from `sql_datasets`.

    Returns `(slot_results, resolved_legacy_hooks, effective_config_overrides)`.
    """
    if not sql_datasets:
        return {}, {}, {}
    effective_spec: dict[str, Any] = {
        "extends": extends,
        "slots": spec.get("slots"),
        "config": config if isinstance(config, Mapping) else spec.get("config"),
    }
    bindings = slots.extract_spec_slot_bindings(
        effective_spec,
        extends=extends,
        include_legacy_hooks=True,
    )
    if not bindings:
        return {}, {}, {}

    contracts = dict(slot_contracts or {})
    if not contracts:
        ext_base = str(extends or "").split("@", 1)[0].strip()
        if ext_base == "sales_forecast":
            contracts = dict(slots.SALES_FORECAST_SLOT_CONTRACTS)
        else:
            contracts = dict(slots.SALES_ANALYTICS_SLOT_CONTRACTS)

    slot_results = slots.resolve_slot_results_from_datasets(
        bindings=bindings,
        slot_contracts=contracts,
        sql_datasets=sql_datasets,
        queries=spec.get("queries") if isinstance(spec.get("queries"), Mapping) else None,
    )
    resolved_hooks, cfg_overrides = slots.slot_results_to_legacy_hook_results(slot_results)
    return slot_results, resolved_hooks, cfg_overrides


def _resolve_sql_hooks(
    config: Mapping[str, Any] | None,
    *,
    extends: str | None,
    sql_datasets: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Backwards-compatible helper delegating legacy hook resolution through `slots.py`."""
    if not isinstance(config, Mapping) or not sql_datasets:
        return {}, {}
    _, resolved, cfg_overrides = _resolve_sql_slots_and_hooks(
        {"config": config, "extends": extends},
        config,
        extends=extends,
        sql_datasets=sql_datasets,
    )
    return resolved, cfg_overrides


def _compact_narrative_outputs(outputs: Any, *, max_list: int = 6) -> Any:
    """Keep all declared outputs' key numbers/headlines while dropping bulky nested arrays & repeated boilerplate."""
    if not isinstance(outputs, list):
        return _strip_heavy_lineage(outputs, max_list=max_list)

    def _prune(obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k in {
                    "table_markdown",
                    "rows_omitted",
                    "excluded_missing_amount",
                    "notes",
                    "guidance",
                    "context",
                    "freshness",
                    "owner_labels",
                    "definition_version",
                    "source_definition_version",
                    "daily_fractions",
                    "alignments",
                    "windows",
                    "buckets",
                    "monthly",
                    "by_rep",
                    "by_stage",
                    "start_boundary",
                    "end_boundary",
                    "in_window_closed_summary",
                    "non_team_reps",
                    "members",
                    "field_coverage",
                    "dimensions",
                    "calibration",
                }:
                    if k == "alignments" and isinstance(v, Mapping):
                        out[k] = {
                            ak: {
                                fk: fv
                                for fk, fv in av.items()
                                if fk not in {"rows", "series", "points", "daily"}
                            }
                            for ak, av in v.items()
                            if isinstance(av, Mapping)
                        }
                    elif k == "windows" and isinstance(v, Mapping):
                        out[k] = {
                            wk: {
                                fk: fv
                                for fk, fv in wv.items()
                                if fk in {
                                    "window",
                                    "label",
                                    "status",
                                    "headline",
                                    "start_date",
                                    "end_date",
                                    "start_open",
                                    "end_open",
                                    "net_change",
                                    "new",
                                    "pulled_in",
                                    "upsized",
                                    "closed_won",
                                    "slipped",
                                    "closed_lost",
                                    "downsized",
                                    "history_syncing",
                                    "history_anchored",
                                    "history_starts_date",
                                    "reason",
                                }
                            }
                            for wk, wv in v.items()
                            if isinstance(wv, Mapping)
                        }
                    elif k == "buckets" and isinstance(v, list):
                        out[k] = [
                            {
                                bk: bv
                                for bk, bv in b.items()
                                if bk in {"key", "label", "amount", "signed_amount", "count"}
                            }
                            for b in v[:10]
                            if isinstance(b, Mapping)
                        ]
                    elif k == "dimensions" and isinstance(v, Mapping):
                        out[k] = {
                            dk: {
                                fk: fv
                                for fk, fv in dv.items()
                                if fk in {"label", "headline", "status", "populated_pct"}
                            }
                            for dk, dv in list(v.items())[:max_list]
                            if isinstance(dv, Mapping)
                        }
                    continue
                out[k] = _prune(v)
            return out
        if isinstance(obj, list):
            return [_prune(item) for item in obj[:max_list]]
        return obj

    compacted: list[Any] = []
    for item in outputs:
        if isinstance(item, Mapping):
            oid = str(item.get("id") or "")
            entry: dict[str, Any] = {}
            for k, v in item.items():
                if k in {"id", "title", "columns", "row_count"}:
                    entry[k] = v
                elif k == "rows" and isinstance(v, list) and oid in _WATERFALL_OUTPUT_IDS:
                    cap_n = max(max_list, 9) if max_list >= 6 else max(max_list, 6)
                    trimmed_rows = _strip_heavy_lineage(_trim_waterfall_rows(v, max_rows=cap_n), max_list=cap_n)
                    entry[k] = [_prune(row) for row in trimmed_rows]
                else:
                    entry[k] = _prune(_strip_heavy_lineage(v, max_list=max_list))
            compacted.append(entry)
        else:
            compacted.append(_prune(_strip_heavy_lineage(item, max_list=max_list)))
    return compacted


def _build_ui_narrative(
    structured: Mapping[str, Any],
    *,
    dash_result: Mapping[str, Any] | None = None,
    max_bytes: int = NARRATIVE_MAX_BYTES,
) -> dict[str, Any]:
    """Build compact governed JSON narrative for the 2nd TextContent block in `include_ui=True` mode."""
    pkg = structured.get("package") if isinstance(structured.get("package"), Mapping) else {}
    narrative: dict[str, Any] = {
        "citation": pkg.get("citation"),
        "package": dict(pkg),
        "headline": structured.get("headline"),
        "as_of": structured.get("as_of"),
        "is_demo": bool(structured.get("is_demo")),
        "freshness": structured.get("freshness"),
        "_untrusted_data_notice": UNTRUSTED_DATA_NOTICE,
    }
    if structured.get("run_id") is not None:
        narrative["run_id"] = structured["run_id"]
    if structured.get("active_scenario") is not None:
        narrative["active_scenario"] = structured["active_scenario"]
    if structured.get("params"):
        narrative["params"] = structured["params"]

    if isinstance(dash_result, Mapping):
        if isinstance(dash_result.get("executive_kpis"), list):
            narrative["executive_kpis"] = [
                {
                    k: kpi[k]
                    for k in ("id", "label", "value", "delta", "context", "detail", "tone", "status")
                    if k in kpi and kpi[k] is not None
                }
                for kpi in dash_result["executive_kpis"]
                if isinstance(kpi, Mapping)
            ]
        if isinstance(dash_result.get("overview"), Mapping):
            ov_src = dash_result["overview"]
            ov_compact = {
                k: ov_src[k]
                for k in ("calendar", "goal", "same_day", "coverage", "thresholds", "coverage_thresholds")
                if k in ov_src
            }
            if isinstance(ov_src.get("pacing_curve"), Mapping):
                ov_compact["pacing_curve"] = {
                    k: v for k, v in ov_src["pacing_curve"].items() if k != "daily_fractions"
                }
            narrative["overview"] = ov_compact
        if isinstance(dash_result.get("strategy_outlook"), Mapping) and dash_result["strategy_outlook"]:
            narrative["strategy_outlook"] = dict(dash_result["strategy_outlook"])
        if isinstance(dash_result.get("analyst_brief"), Mapping) and dash_result["analyst_brief"]:
            narrative["analyst_brief"] = dict(dash_result["analyst_brief"])
        if isinstance(dash_result.get("attention_signals"), list) and dash_result["attention_signals"]:
            narrative["attention_signals"] = [
                {
                    k: sig[k]
                    for k in ("id", "label", "severity", "title", "detail")
                    if k in sig and sig[k] is not None
                }
                for sig in dash_result["attention_signals"][:6]
                if isinstance(sig, Mapping)
            ]
        if isinstance(dash_result.get("recommended_views"), list) and dash_result["recommended_views"]:
            narrative["recommended_views"] = [
                {
                    k: rec[k]
                    for k in ("id", "title", "eyebrow", "outlook", "driver", "lever", "impact_label", "horizon")
                    if k in rec and rec[k] is not None
                }
                for rec in dash_result["recommended_views"][:3]
                if isinstance(rec, Mapping)
            ]

    outputs_src = structured.get("outputs")
    narrative["outputs"] = _compact_narrative_outputs(outputs_src, max_list=6)
    clean = json_safe(narrative)

    def _size(obj: Mapping[str, Any]) -> int:
        return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    if _size(clean) <= max_bytes:
        return clean

    clean["outputs"] = json_safe(_compact_narrative_outputs(outputs_src, max_list=3))
    if _size(clean) <= max_bytes:
        return clean

    if isinstance(outputs_src, list):
        summarized: list[dict[str, Any]] = []
        for item in outputs_src:
            if not isinstance(item, Mapping):
                continue
            if "data" in item and isinstance(item.get("data"), Mapping):
                data = item["data"]
                slim_data = {
                    k: v
                    for k, v in data.items()
                    if k in {
                        "status",
                        "display_state",
                        "headline",
                        "period",
                        "as_of",
                        "summary",
                        "team",
                        "overall",
                        "start_open",
                        "end_open",
                        "net_change",
                        "new",
                        "pulled_in",
                        "upsized",
                        "closed_won",
                        "slipped",
                        "closed_lost",
                        "downsized",
                        "history_syncing",
                        "history_anchored",
                        "history_starts_date",
                        "reason",
                    }
                }
                if isinstance(data.get("alignments"), Mapping):
                    slim_data["alignments"] = {
                        ak: {
                            fk: fv
                            for fk, fv in av.items()
                            if fk not in {"rows", "series", "points", "daily"}
                        }
                        for ak, av in data["alignments"].items()
                        if isinstance(av, Mapping)
                    }
                summarized.append({
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "data": json_safe(slim_data),
                })
            else:
                rows = item.get("rows")
                oid = str(item.get("id") or "")
                kept_rows = (
                    _trim_waterfall_rows(rows, max_rows=6)
                    if isinstance(rows, list) and oid in _WATERFALL_OUTPUT_IDS
                    else (list(rows)[:2] if isinstance(rows, list) else None)
                )
                summarized.append(
                    json_safe({
                        "id": item.get("id"),
                        "title": item.get("title"),
                        **({"columns": item["columns"]} if "columns" in item else {}),
                        **({"row_count": item["row_count"]} if "row_count" in item else {}),
                        **({"rows": kept_rows} if kept_rows is not None else {}),
                    })
                )
        clean["outputs"] = summarized
    if _size(clean) <= max_bytes:
        return clean

    for optional_key in ("recommended_views", "attention_signals", "overview", "analyst_brief"):
        clean.pop(optional_key, None)
        if _size(clean) <= max_bytes:
            return clean
    return clean


def _compact_structured_content(sc: dict[str, Any]) -> dict[str, Any]:
    """Guarantee model-facing structuredContent stays strictly <= HEADLESS_MAX_BYTES (120 KB) in both UI & headless modes."""
    encoded = json.dumps(sc, default=str).encode("utf-8")
    if len(encoded) <= HEADLESS_MAX_BYTES:
        return sc
    trimmed = deepcopy(sc)
    if isinstance(trimmed.get("outputs"), list):
        trimmed["outputs"] = _strip_heavy_lineage(trimmed["outputs"], max_list=40)
    encoded = json.dumps(trimmed, default=str).encode("utf-8")
    if len(encoded) <= HEADLESS_MAX_BYTES:
        return trimmed
    if isinstance(trimmed.get("outputs"), list):
        trimmed["outputs"] = _strip_heavy_lineage(trimmed["outputs"], max_list=15)
    return trimmed


def execute_package(
    reader: Reader,
    *,
    package: str,
    version: str | None = None,
    draft: bool = False,
    view: str | None = None,
    params: Mapping[str, Any] | None = None,
    selection: Mapping[str, Any] | None = None,
    scenario: str | None = None,
    include_ui: bool = True,
    refresh: bool = False,
    writer: Reader | None = None,
    on_refresh: Callable[[UUID], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute either official package (`sales_analytics`, `sales_forecast`) or any workspace fork deterministically."""
    cache_cm = reader.cached_reads() if hasattr(reader, "cached_reads") else nullcontext()
    with cache_cm:
        return _execute_package_inner(
            reader,
            package=package,
            version=version,
            draft=draft,
            view=view,
            params=params,
            selection=selection,
            scenario=scenario,
            include_ui=include_ui,
            refresh=refresh,
            writer=writer,
            on_refresh=on_refresh,
        )


def _execute_package_inner(
    reader: Reader,
    *,
    package: str,
    version: str | None = None,
    draft: bool = False,
    view: str | None = None,
    params: Mapping[str, Any] | None = None,
    selection: Mapping[str, Any] | None = None,
    scenario: str | None = None,
    include_ui: bool = True,
    refresh: bool = False,
    writer: Reader | None = None,
    on_refresh: Callable[[UUID], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    t0 = perf_counter()
    rec = resolve_package_record(reader, package, version=version, draft=draft)
    slug = rec["name"]
    spec = rec["spec"]
    row_scope = rec["effective_row_scope"]
    params_dict = dict(params or {})
    sel_dict = dict(selection or {})

    refresh_outcome: dict[str, Any] | None = None
    if refresh:
        refresh_outcome = sync_refresh.trigger_refresh(
            team_id=reader.team_id,
            on_refresh=on_refresh,
            is_demo=bool(reader.actor.is_demo),
        )

    active_scenario, merged_config = _resolve_active_scenario(spec, scenario)

    ws = reader.workspace() or {}
    prof = reader.semantic_profile() or {}
    tz_name = canonicalize_timezone(ws.get("timezone"))
    fy_month = validate_fy_start_month(prof.get("fiscal_year_start_month"))
    as_of_arg = sel_dict.get("as_of") or params_dict.get("as_of")
    period_arg = sel_dict.get("period") or params_dict.get("period") or params_dict.get("quarter")

    # 1. Execute custom SQL queries defined on the package (when Postgres is available).
    spec_queries = all_spec_queries(spec)
    sql_datasets: dict[str, dict[str, Any]] = {}
    if spec_queries and getattr(reader, "conn", None) is not None:
        query_list = []
        for q in spec_queries:
            sql_text = str(q["sql"])
            declared_params = set(re.findall(r"%\(([a-zA-Z_][a-zA-Z0-9_]*)\)s", sql_text))
            query_defaults = q.get("defaults") or {}
            bound_params = {
                **{k: v for k, v in query_defaults.items() if k in declared_params},
                **{k: v for k, v in params_dict.items() if k in declared_params},
            }
            query_list.append(
                {
                    "name": q["name"],
                    "sql": sql_text,
                    "params": bound_params,
                }
            )
        sql_datasets = execute_datasets(
            reader,
            query_list,
            row_scope=row_scope,
            as_of_date=as_of_arg,
        )

    # 2. Resolve engine-declared SQL slots (`slots.py`) + legacy hooks and execute registered BaseEngine.
    extends_slug = (rec["extends"] or "").split("@", 1)[0]
    direct_engine = get_base_engine(slug)
    engine_target = slug if direct_engine is not None else extends_slug
    target_engine = direct_engine or get_base_engine(engine_target)
    if target_engine is not None and target_engine.source == "local_l3" and not allow_local_engines():
        raise PackageError(
            f"Local Tier L3 engine '{target_engine.name}' is disabled (requires self-hosted FORKOPS_ALLOW_LOCAL_ENGINES=1)."
        )

    extends_citation = rec["extends"] or (target_engine.citation if target_engine is not None else None)
    resolved_slots, resolved_sql_hooks, hook_cfg_overrides = _resolve_sql_slots_and_hooks(
        spec,
        merged_config,
        extends=extends_citation,
        sql_datasets=sql_datasets,
        slot_contracts=target_engine.slot_contracts if target_engine is not None else None,
    )
    effective_config = deepcopy(merged_config)
    for hk, hv in hook_cfg_overrides.items():
        if isinstance(hv, Mapping) and isinstance(effective_config.get(hk), Mapping):
            effective_config[hk] = {**effective_config[hk], **hv}
        else:
            effective_config[hk] = deepcopy(hv)
    freshness = sync_refresh.check_refresh_status(reader)

    views = list(spec.get("views") or [])
    if not views and engine_target == "sales_analytics":
        views = _default_revenue_pulse_views(spec)
    requested_native_metrics, needs_native_overview = _collect_requested_native_metrics(spec, views)
    needs_revenue_pulse = (
        engine_target == "sales_analytics"
        or bool(requested_native_metrics)
        or needs_native_overview
    )

    outputs: list[dict[str, Any]] = []
    engine_datasets: dict[str, dict[str, Any]] = {}
    as_of_str: str = str(as_of_arg or local_date(utcnow(), timezone_name=tz_name).isoformat())
    diagnostics: dict[str, Any] = {}
    engine_headline: str | None = None
    base_dashboard_data: dict[str, Any] | None = None
    rp_dash_result: dict[str, Any] | None = None
    starter_cards_data: dict[str, Any] = {}
    starter_metrics_data: dict[str, Any] = {}
    pipeline_id_val: str | None = prof.get("default_pipeline_id")
    pipeline_label_val: str = _resolve_pipeline_label(reader, pipeline_id_val)
    compare_arg = str(sel_dict.get("compare") or params_dict.get("compare") or "quarter")
    spec_rules = list(spec.get("rules") or [])
    pkg_overrides = rec.get("overrides") if isinstance(rec.get("overrides"), Mapping) else None
    rb_for_exec = load_engine_rulebook(reader)
    rb_payload_for_engine: dict[str, Any] = {
        "version": rb_for_exec.get("rulebook_version"),
        "rulebook_version": rb_for_exec.get("rulebook_version"),
        "shared_rules": list(rb_for_exec.get("shared_rules") or ()),
        "profile": dict(rb_for_exec),
    }

    if needs_revenue_pulse:
        sa_engine = get_base_engine("sales_analytics")
        assert sa_engine is not None
        if as_of_arg is None and reader.actor.is_demo:
            snaps = reader.rows("snapshots")
            if snaps:
                latest_snap = max(snaps, key=lambda s: s["taken_at"])
                as_of_arg = local_date(latest_snap["taken_at"], timezone_name=tz_name).isoformat()
        sa_params = {
            **params_dict,
            **({"period": str(period_arg)} if period_arg else {}),
            "compare": compare_arg if compare_arg in {"month", "quarter", "year"} else "quarter",
        }
        rp_res = invoke_base_engine(
            sa_engine,
            reader,
            config=effective_config,
            params=sa_params,
            row_scope=row_scope,
            as_of=str(as_of_arg) if as_of_arg else None,
            sql_hook_results=resolved_sql_hooks or None,
            slot_results=resolved_slots or None,
            rules=spec_rules or None,
            package_rules=spec_rules or None,
            package_overrides=pkg_overrides,
        )
        as_of_str = str(rp_res.get("as_of") or as_of_str)
        pipeline_id_val = rp_res.get("pipeline_id") or pipeline_id_val
        pipeline_label_val = str(rp_res.get("pipeline_label") or pipeline_label_val)
        if engine_target == "sales_analytics":
            outputs = list(rp_res.get("outputs") or [])
            if rp_res.get("overrides_rulebook") is not None:
                diagnostics["overrides_rulebook"] = rp_res["overrides_rulebook"]
            if rp_res.get("rulebook_version") is not None:
                diagnostics["rulebook_version"] = rp_res["rulebook_version"]
            if rp_res.get("rule_impacts"):
                diagnostics["rule_impacts"] = rp_res["rule_impacts"]

        if include_ui:
            rp_bundle = dashboard_builder.build_revenue_pulse_bundle(
                reader,
                rp_res,
                config=effective_config,
                resolved_theme=resolve_theme(spec.get("theme")),
                effective_title=str(spec.get("title") or slug),
                citation=rec["citation"],
                parent=rec["parent"],
                metrics=requested_native_metrics or None,
                base_views=spec.get("base_views") if isinstance(spec.get("base_views"), Mapping) else None,
                freshness=freshness,
                is_owner=(rec["role"] == "owner" and not reader.actor.is_demo),
            )
            rp_dash_result = rp_bundle.get("dash_result")
            base_dashboard_data = rp_bundle["base_dashboard"]
            starter_cards_data = rp_bundle["starter_cards"]
            starter_metrics_data = rp_bundle["starter_metrics"]
            engine_datasets = {**engine_datasets, **rp_bundle["base_datasets"]}
            pipeline_id_val = rp_bundle["pipeline_id"] or pipeline_id_val
            pipeline_label_val = rp_bundle["pipeline_label"] or pipeline_label_val
        else:
            # Project base:* datasets only when needed in headless mode without heavy UI SVG geometry.
            sections = rp_res.get("sections") or {}
            dash_views_stub = {
                "views": {
                    "pacing": sections.get("historical_pacing") or {},
                    "pipeline_movement": sections.get("pipeline_movement") or {},
                    "coverage": sections.get("coverage") or {},
                    "sales_trends": sections.get("sales_trends") or {},
                    "where_we_win": sections.get("where_we_win") or {},
                }
            }
            engine_datasets = {**engine_datasets, **(base_datasets.project_base_datasets(dash_views_stub) or {})}

    if target_engine is not None and target_engine.name != "sales_analytics":
        if as_of_arg is None and reader.actor.is_demo:
            snaps = reader.rows("snapshots")
            if snaps:
                latest_snap = max(snaps, key=lambda s: s["taken_at"])
                as_of_arg = local_date(latest_snap["taken_at"], timezone_name=tz_name).isoformat()
        eng_params = {
            **params_dict,
            **({"period": period_arg} if period_arg else {}),
            **({"cycle_key": sel_dict["cycle_key"]} if sel_dict.get("cycle_key") and not params_dict.get("cycle_key") else {}),
        }
        eng_res = invoke_base_engine(
            target_engine,
            reader,
            config=effective_config,
            params=eng_params,
            row_scope=row_scope,
            as_of=str(as_of_arg) if as_of_arg else None,
            sql_hook_results=resolved_sql_hooks or None,
            slot_results=resolved_slots or None,
            slots=spec.get("slots") or None,
            rules=spec_rules or None,
            rulebook=rb_payload_for_engine,
        )
        as_of_str = str(eng_res.get("as_of") or as_of_str)
        if isinstance(eng_res.get("headline"), str) and eng_res["headline"].strip():
            engine_headline = eng_res["headline"].strip()[:220]
        raw_outputs = eng_res.get("outputs")
        if isinstance(raw_outputs, list):
            outputs = raw_outputs
        elif isinstance(raw_outputs, Mapping):
            outputs = [{"id": k, "title": str(k).replace("_", " ").title(), "data": v} for k, v in raw_outputs.items()]
        engine_datasets = {**engine_datasets, **_engine_outputs_to_datasets(target_engine, outputs)}
        raw_ds = eng_res.get("datasets")
        if isinstance(raw_ds, Mapping):
            engine_datasets.update({str(k): dict(v) for k, v in raw_ds.items() if isinstance(v, Mapping)})
        if isinstance(eng_res.get("diagnostics"), Mapping):
            diagnostics = dict(eng_res["diagnostics"])

    combined_datasets = {**engine_datasets, **sql_datasets}

    if not views:
        views = [
            {
                "id": "overview",
                "title": str(spec.get("title") or slug),
                "mode": "blocks",
                "blocks": [
                    {
                        "id": "summary_callout",
                        "kind": "callout",
                        "title": str(spec.get("title") or slug),
                        "template": engine_headline or _extract_headline(slug, outputs, str(spec.get("title") or slug)),
                        "span": 12,
                    }
                ],
            }
        ]

    active_view = view if (view and any(v.get("id") == view for v in views)) else str(views[0]["id"])
    headline = engine_headline or _extract_headline(slug, outputs, str(spec.get("title") or slug))
    exec_ms = round((perf_counter() - t0) * 1000.0, 2)

    # 3. Record run + M3 provenance lineage in public.package_runs when a writable DB connection is available.
    rb_for_lineage = rb_for_exec
    rb_ver_lineage = (
        diagnostics.get("rulebook_version")
        if diagnostics.get("rulebook_version") is not None
        else (
            (diagnostics.get("overrides_rulebook") or {}).get("rulebook_version")
            if isinstance(diagnostics.get("overrides_rulebook"), Mapping)
            else rb_for_lineage.get("rulebook_version")
        )
    )
    lineage_rules = [
        *(rb_for_lineage.get("shared_rules") or ()),
        *(spec.get("rules") or ()),
    ]
    run_lineage = build_run_lineage(
        spec=spec,
        effective_config=effective_config,
        rulebook_version=rb_ver_lineage,
        effective_rules=lineage_rules,
        parent_package_version=rec.get("parent") or rec.get("extends"),
        rule_impacts=diagnostics.get("rule_impacts"),
    )
    run_id: str | None = None
    if writer is not None and getattr(writer, "conn", None) is not None and not reader.actor.is_demo:
        try:
            pstore = PackageStore(writer.conn, reader.team_id)
            rid = pstore.record_run(
                package=slug,
                version=rec["version"],
                outputs=json_safe(outputs),
                row_scope=row_scope,
                executed_by_user_id=reader.actor.actor_user_id,
                executed_by_email=reader.actor.actor_email,
                scenario_name=active_scenario,
                params=params_dict,
                selection=sel_dict,
                headline=headline,
                rulebook_version=run_lineage["rulebook_version"],
                parent_package_version=run_lineage["parent_package_version"],
                applied_rules_digest=run_lineage["applied_rules_digest"],
                rule_impacts=run_lineage["rule_impacts"],
            )
            run_id = str(rid)
        except Exception as rec_exc:
            logging.getLogger(__name__).warning(
                "Failed to record package_runs entry for package=%s (%s)",
                slug,
                type(rec_exc).__name__,
            )
            run_id = None

    # 4. Canonical model-facing structuredContent (100% parity between headless and UI modes, <= 120 KB).
    structured: dict[str, Any] = _compact_structured_content(
        json_safe(
            {
                "schema_version": 2,
                "run_id": run_id,
                "package": {
                    "name": slug,
                    "title": str(spec.get("title") or slug),
                    "summary": str(spec.get("summary") or ""),
                    "version": rec["version"],
                    "citation": rec["citation"],
                    "parent": rec["parent"],
                    "role": rec["role"],
                    "is_official": rec["is_official"],
                    "active_view": active_view,
                    "tier": classify_package_tier(spec, has_engine_py=rec["is_official"]),
                },
                "as_of": as_of_str,
                "headline": headline,
                "is_demo": bool(reader.actor.is_demo),
                "active_scenario": active_scenario,
                "selection": sel_dict or None,
                "params": params_dict,
                "freshness": freshness,
                "outputs": outputs,
                "diagnostics": diagnostics or None,
                "execution_ms": exec_ms,
                "include_ui": bool(include_ui),
                "_untrusted_data_notice": UNTRUSTED_DATA_NOTICE,
                "_untrusted_fields": ["outputs", "headline", "diagnostics"],
                **({"refresh_outcome": refresh_outcome} if refresh_outcome is not None else {}),
                **({"draft": rec["draft_info"]} if rec["is_draft"] else {}),
            }
        )
    )

    if not include_ui:
        return {
            "structured_content": structured,
            "meta": None,
            "text": None,
        }

    # 5. Build interactive SEP-1865 MCP App payload.
    deals_index, deal_count, deals_truncated = _build_deals_index(reader, row_scope)
    active_view_obj = next((v for v in views if v.get("id") == active_view), views[0])
    loaded_geo = geo_packs.collect_view_geo_packs(active_view_obj)

    # Deduplicate redundant payload blobs (`queries` aliases `datasets` in package-v2-payload.js;
    # native Sales Analytics renders strictly from `base_dashboard` when no sandbox/editorial view exists).
    has_custom_sandbox = any(view_mode(v) in {"sandbox", "editorial"} for v in views)
    native_rp_only = (
        base_dashboard_data is not None
        and engine_target == "sales_analytics"
        and not has_custom_sandbox
    )
    if base_dashboard_data is not None and isinstance(base_dashboard_data.get("cards"), Mapping):
        base_card_keys = set(base_dashboard_data["cards"].keys())
        dedup_starter_cards = {k: v for k, v in starter_cards_data.items() if k not in base_card_keys}
    else:
        dedup_starter_cards = starter_cards_data
    stock_views_modified = _are_stock_views_modified(rec, engine_target, views)
    custom_js_allowed = allow_custom_view_js()
    serialized_views, custom_js_stripped = _sanitize_views_for_js_policy(
        views,
        custom_js_allowed=custom_js_allowed,
    )

    ui_payload = json_safe(
        {
            "schema_version": 2,
            "package": {
                "name": slug,
                "title": str(spec.get("title") or slug),
                "summary": str(spec.get("summary") or ""),
                "version": rec["version"],
                "parent": rec["parent"],
                "citation": rec["citation"],
                "role": rec["role"],
                "preview": False,
                "manage_enabled": rec["role"] == "owner" and not reader.actor.is_demo,
                "active_view": active_view,
                **({"pinned_version": True} if rec["pinned_version"] else {}),
            },
            "view_id": active_view,
            "as_of": as_of_str,
            "generated_at": utcnow().isoformat(),
            "freshness": freshness,
            "is_demo": bool(reader.actor.is_demo),
            "demo_public": bool(reader.actor.is_demo),
            "pipeline_id": pipeline_id_val,
            "pipeline_label": pipeline_label_val,
            "semantic_profile": {
                "currency_code": prof.get("currency_code") or "USD",
                "fiscal_year_start_month": fy_month,
            },
            "params_schema": [
                {
                    "name": p["name"],
                    "label": p.get("label") or p["name"],
                    "type": p.get("type") or "string",
                    "default": p.get("default"),
                    "value": params_dict.get(p["name"], p.get("default")),
                    "scope": p.get("scope") or "global",
                }
                for p in (spec.get("params") or [])
                if isinstance(p, Mapping) and p.get("name")
            ],
            "params": params_dict,
            "starter_metrics": {} if native_rp_only else starter_metrics_data,
            "starter_cards": dedup_starter_cards,
            "base_dashboard": base_dashboard_data,
            "datasets": combined_datasets,
            "queries": {} if native_rp_only else combined_datasets,
            "deals_by_id": deals_index,
            "deals_truncated": deals_truncated,
            "deal_count": deal_count,
            "geo_packs": loaded_geo,
            "cache_hit": False,
            "execution_ms": exec_ms,
            "views": serialized_views,
            "outputs": outputs,
            "workflows": list(spec.get("workflows") or []),
            "scenarios": list(spec.get("scenarios") or []),
            "active_scenario": active_scenario,
            "config": {
                k: v
                for k, v in (effective_config or {}).items()
                if k not in {"custom_play_queries", "deal_filter_query", "stage_weights_query"}
            },
            "diagnostics": diagnostics or None,
            "headline": headline,
            "draft": rec["draft_info"],
            "extends": rec["extends"],
            **({"stock_views_modified": True} if stock_views_modified else {}),
            **({"custom_view_js_disabled": True} if (not custom_js_allowed or custom_js_stripped) else {}),
            "selection": sel_dict or None,
            "theme": resolve_theme(spec.get("theme")),
        }
    )

    meta: dict[str, Any] = {
        "ui": {"resourceUri": app_shell.URI},
        "ui/resourceUri": app_shell.URI,
        "package_v2_payload": pack_package_v2_payload(ui_payload),
    }
    if refresh_outcome is not None:
        meta["refresh_outcome"] = refresh_outcome

    banner = (
        f"Package v2 HTML App included for {rec['citation']}. "
        f"{headline} "
        "In hosts without MCP App support, or for executive analysis, use the governed summary below."
    )
    narrative = _build_ui_narrative(structured, dash_result=rp_dash_result)
    narrative_json = json.dumps(narrative, separators=(",", ":"), ensure_ascii=False)

    return {
        "structured_content": structured,
        "meta": meta,
        "text": banner,
        "texts": [banner, narrative_json],
    }


def execute_package_view(
    reader: Reader,
    *,
    package: str,
    view_id: str,
    version: str | None = None,
    draft: bool = False,
    params: Mapping[str, Any] | None = None,
    selection: Mapping[str, Any] | None = None,
    scenario: str | None = None,
    geo_pack: str | None = None,
    refresh: bool = False,
    on_refresh: Callable[[UUID], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Hydrate a single tab or lazy SVG geo_pack for the interactive MCP App."""
    if geo_pack:
        pack = geo_packs.get_geo_pack(geo_pack)
        return {
            "structured_content": {
                "schema_version": 2,
                "geo_pack": geo_pack,
                "found": pack is not None,
            },
            "meta": {
                "package_v2_payload": pack_package_v2_payload(
                    {
                        "schema_version": 2,
                        "package": {"name": package, "title": package, "version": version or "v1", "citation": f"{package}@{version or 'v1'}"},
                        "views": [{"id": view_id, "title": view_id, "mode": "blocks", "blocks": []}],
                        "geo_packs": {geo_pack: pack} if pack else {},
                    }
                )
            },
            "text": f"Geo pack {geo_pack} loaded.",
        }
    return execute_package(
        reader,
        package=package,
        version=version,
        draft=draft,
        view=view_id,
        params=params,
        selection=selection,
        scenario=scenario,
        include_ui=True,
        refresh=refresh,
        on_refresh=on_refresh,
    )


def execute_workflow(
    reader: Reader,
    *,
    package: str,
    workflow: str,
    version: str | None = None,
    params: Mapping[str, Any] | None = None,
    selection: Mapping[str, Any] | None = None,
    scenario: str | None = None,
) -> dict[str, Any]:
    """Resolve a governed BYO-token workflow prompt + deterministic outputs (ZERO server LLM calls)."""
    rec = resolve_package_record(reader, package, version=version, draft=False)
    spec = rec["spec"]
    workflows = list(spec.get("workflows") or [])
    target = next((w for w in workflows if isinstance(w, Mapping) and w.get("id") == workflow), None)
    if target is None:
        available = [str(w.get("id")) for w in workflows if isinstance(w, Mapping) and w.get("id")]
        raise PackageError(
            f"Unknown workflow '{workflow}' in package '{rec['name']}'. "
            f"Available: {', '.join(available) or 'none'}."
        )

    run_res = execute_package(
        reader,
        package=package,
        version=version,
        params=params,
        selection=selection,
        scenario=scenario,
        include_ui=False,
    )
    sc = run_res["structured_content"]
    return json_safe(
        {
            "package": rec["name"],
            "citation": rec["citation"],
            "workflow": {
                "id": target.get("id"),
                "title": target.get("title"),
                "description": target.get("description") or "",
                "output_format": target.get("output_format") or "brief",
                "prompt": target.get("prompt") or target.get("prompt_template") or "",
            },
            "as_of": sc.get("as_of"),
            "headline": sc.get("headline"),
            "outputs": sc.get("outputs") or [],
            "freshness": sc.get("freshness"),
            "spec_digest": compute_spec_sha256(spec)[:16],
            "_untrusted_data_notice": UNTRUSTED_DATA_NOTICE,
            "_untrusted_fields": ["outputs", "headline", "workflow.prompt"],
        }
    )


MAX_PACKAGE_DEAL_IDS = 500
MAX_PACKAGE_DEALS_OFFSET = 10_000


def get_package_deals(
    reader: Reader,
    *,
    package: str,
    hubspot_ids: Sequence[str] | None = None,
    offset: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    """Return paginated, row-scoped Source Deals lineage records for the UI drawer."""
    if hubspot_ids is not None and len(hubspot_ids) > MAX_PACKAGE_DEAL_IDS:
        raise QueryError(f"hubspot_ids may contain at most {MAX_PACKAGE_DEAL_IDS} IDs per request.")
    raw_offset = int(offset)
    if raw_offset < 0 or raw_offset > MAX_PACKAGE_DEALS_OFFSET:
        raise QueryError(f"offset must be between 0 and {MAX_PACKAGE_DEALS_OFFSET}.")

    rec = resolve_package_record(reader, package)
    deals_index, total_visible, _ = _build_deals_index(reader, rec["effective_row_scope"])
    if hubspot_ids:
        wanted = [str(x).strip() for x in hubspot_ids if str(x).strip()]
        rows = [deals_index[hid] for hid in wanted if hid in deals_index]
    else:
        rows = list(deals_index.values())
    safe_offset = raw_offset
    safe_limit = max(1, min(200, int(limit)))
    page = rows[safe_offset : safe_offset + safe_limit]
    out_deals: dict[str, Any] = {
        "package": rec["name"],
        "total": len(rows),
        "total_visible": total_visible,
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": (safe_offset + safe_limit) < len(rows),
        "deals": page,
    }
    attach_untrusted_boundary(out_deals, fields=["deals[].name", "deals[].stage", "deals[].owner"])
    return out_deals


def get_pipeline_movement_range(
    reader: Reader,
    *,
    start_date: str,
    end_date: str,
    period: str | None = None,
    package: str = "sales_analytics",
) -> dict[str, Any]:
    """Compute a custom date-range What Moved bridge over bitemporal snapshots."""
    resolve_package_record(reader, package)
    try:
        d_start = date.fromisoformat(start_date.strip())
        d_end = date.fromisoformat(end_date.strip())
    except ValueError:
        raise QueryError("start_date and end_date must be ISO dates (YYYY-MM-DD)") from None
    if d_end < d_start:
        raise QueryError("end_date must be on or after start_date")

    return json_safe(
        dashboard_builder.build_movement_range_response(
            reader,
            start_date=d_start.isoformat(),
            end_date=d_end.isoformat(),
            period=period,
        )
    )


def get_recorded_run(reader: Reader, run_id: str) -> dict[str, Any]:
    """Fetch a persisted `package_runs` row strictly scoped to the caller's tenant, RLS, and row_scope."""
    try:
        rid = UUID(str(run_id).strip())
    except ValueError:
        raise QueryError("run_id must be a valid UUID") from None
    if getattr(reader, "conn", None) is None:
        raise QueryError("Persisted run history requires a PostgreSQL-backed workspace.")

    rls_ctx = reader.rls_scope() if hasattr(reader, "rls_scope") else nullcontext()
    with rls_ctx:
        row = reader.conn.execute(
            """
            SELECT *
            FROM public.package_runs
            WHERE team_id = %s AND run_id = %s
            """,
            (reader.team_id, rid),
        ).fetchone()
    if row is None:
        raise QueryError(f"Package run '{rid}' was not found in this workspace.")

    actor = getattr(reader, "actor", None)
    actor_uid = getattr(actor, "actor_user_id", None) if actor is not None else getattr(reader, "user_id", None)
    run_uid = row.get("executed_by_user_id")
    is_own_run = actor_uid is not None and run_uid is not None and str(run_uid) == str(actor_uid)

    perm_sync = bool(
        getattr(reader, "permission_aware_sync", False)
        or (actor is not None and getattr(actor, "permission_aware_sync", False))
    )
    if perm_sync and not is_own_run:
        raise AccessDeniedError(
            "Under permission-aware sync, callers may only inspect package runs they executed."
        )

    # Non-owners cannot inspect another user's unscoped runs or runs outside an active package_members row_scope.
    if reader.actor_role != "owner" and not is_own_run:
        run_scope = validate_row_scope(row.get("row_scope") or {})
        if not run_scope:
            raise AccessDeniedError("Non-owners cannot access another user's unscoped package run.")
        pkg_slug = str(row.get("package_name") or "").strip()
        actor_email = (
            getattr(actor, "actor_email", None) or getattr(reader, "actor_email", None) or ""
        ).strip().lower()
        pm_match = False
        if pkg_slug and (actor_uid is not None or actor_email):
            pm_rows = reader.conn.execute(
                """
                SELECT row_scope
                FROM public.package_members
                WHERE team_id = %s
                  AND package_name = %s
                  AND status = 'active'
                  AND row_scope <> '{}'::jsonb
                  AND (
                    (%s::uuid IS NOT NULL AND user_id = %s::uuid)
                    OR (%s <> '' AND lower(member_email) = %s)
                  )
                """,
                (reader.team_id, pkg_slug, actor_uid, actor_uid, actor_email, actor_email),
            ).fetchall()
            for pm in pm_rows:
                pm_scope = validate_row_scope(pm.get("row_scope") or {})
                if pm_scope and pm_scope == run_scope:
                    pm_match = True
                    break
        if not pm_match:
            raise AccessDeniedError(
                "Cannot access a package run without an active matching non-empty package_members row_scope."
            )

    out_row = json_safe(dict(row))
    if isinstance(out_row, dict):
        out_row.pop("team_id", None)
        attach_untrusted_boundary(out_row, fields=["outputs", "headline"])
    return out_row
