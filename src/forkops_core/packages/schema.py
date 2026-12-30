"""Unified Package v2 schema, strict validation, surgical patching, semantic diffing, and serialization.

A Package v2 bundles base-package inheritance (`extends`), typed Tier-1 `config`
overrides, governed starter metrics, validated read-only SQL queries over
`forkops_query` views, typed filter parameters, server-computed `outputs`,
versioned agent `workflows`, and sandboxed HTML/CSS/JS views stored as immutable
versions in `workspace_package_versions`.
"""

from __future__ import annotations

import html as html_lib
import json
import math
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from typing import Any

import yaml

from forkops_core.packages.base_datasets import (
    _KIND_PROMOTION_PRESETS,
    _TABLE_PROMOTION_COLUMNS,
    BASE_DATASET_IDS,
    BASE_DATASET_SCHEMAS,
    promote_native_card_block,
)
from forkops_core.packages.config_hooks import extract_spec_config_sql_hooks, validate_hook_query_ref
from forkops_core.packages.errors import PackageError, package_name
from forkops_core.packages.pulse_config import (
    _format_curve_summary,
    deep_merge_config,
    diff_config_from_defaults,
    resolve_revenue_pulse_config,
)
from forkops_core.packages.recipes import RECIPES, resolve_recipe
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES, get_base_engine, list_base_engines
from forkops_core.packages.rules import validate_rules
from forkops_core.packages.slots import validate_slot_bindings
from forkops_core.packages.theme import THEME_FIELD_SET, validate_theme
from forkops_core.time import period_bounds

SCHEMA_VERSION = 2
DEFAULT_PARENT = "sales_analytics@v1"
OFFICIAL_RESERVED_NAMES: frozenset[str] = OFFICIAL_PACKAGE_NAMES
STARTER_METRICS: tuple[str, ...] = (
    "pacing",
    "pipeline_movement",
    "coverage",
    "sales_trends",
    "where_we_win",
)
STARTER_METRIC_SET: frozenset[str] = frozenset(STARTER_METRICS)
DEFAULT_BASE_SECTIONS: tuple[str, ...] = (
    "pacing",
    "pipeline_movement",
    "where_we_win",
)
BASE_KPI_IDS: tuple[str, ...] = (
    "open_pipeline",
    "win_rate",
    "avg_deal_size",
    "median_cycle",
)
BASE_KPI_ID_SET: frozenset[str] = frozenset(BASE_KPI_IDS)
BASE_KPI_LABELS: dict[str, str] = {
    "open_pipeline": "Open Pipeline",
    "win_rate": "Win Rate",
    "avg_deal_size": "Avg Deal Size",
    "median_cycle": "Median Cycle",
}
BASE_SECTION_LABELS: dict[str, str] = {
    "pacing": "Pacing",
    "pipeline_movement": "What moved",
    "coverage": "Coverage",
    "sales_trends": "Sales cycle & deal size",
    "where_we_win": "Where we win",
}
PARAM_TYPES: frozenset[str] = frozenset({"string", "number", "boolean", "date", "period"})
OUTPUT_SOURCE_TYPES: frozenset[str] = frozenset({"query", "starter_metric"})
WORKFLOW_ROLES: frozenset[str] = frozenset({"owner", "viewer"})
WORKFLOW_OUTPUT_FORMATS: frozenset[str] = frozenset({"brief", "table", "memo", "checklist", "json"})

MAX_TITLE_CHARS = 128
MAX_SUMMARY_CHARS = 500
MAX_WHEN_TO_USE_CHARS = 500
MAX_LABEL_CHARS = 64
MAX_SAVE_NOTE_CHARS = 500
MAX_PIPELINE_CHARS = 128
MAX_STRING_PARAM_CHARS = 256
MAX_WORKFLOW_PROMPT_CHARS = 4_000
MAX_PARAMS = 8
MAX_QUERIES = 60
MAX_VIEWS = 24
MAX_VIEW_DATASETS = 8
MAX_BLOCKS_PER_VIEW = 24
MAX_LOCAL_CONTROLS = 8
MAX_OUTPUTS = 24
MAX_WORKFLOWS = 12
MAX_SCENARIOS = 8
MAX_PATCH_OPS = 32
MAX_CONFIG_BYTES = 16_384
MAX_CONFIG_DEPTH = 6
MAX_CONFIG_VALUES = 256
MAX_VIEW_BYTES = 131_072  # 128 KiB UTF-8 per view (html + css + js)
MAX_SPEC_BYTES = 524_288  # 512 KiB UTF-8 total serialized spec / definition_yaml
MAX_CONTEXT_BYTES = 65_536  # 64 KiB UTF-8 context_yaml

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,127}\Z", re.ASCII)
VERSION_RE = re.compile(r"^v[1-9][0-9]{0,30}\Z", re.ASCII)
CITATION_RE = re.compile(r"^[a-z][a-z0-9_]{0,127}@v[1-9][0-9]{0,30}\Z", re.ASCII)
PARAM_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}\Z", re.ASCII)
QUERY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z", re.ASCII)
VIEW_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}\Z", re.ASCII)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z", re.ASCII)
_CALLOUT_TOKEN_RE = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")
_CALLOUT_DS_EXPR_RE = re.compile(
    r"^((?:base:)?[a-zA-Z_][a-zA-Z0-9_]*)(?:\[\s*(\d+)\s*\])?\.([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\|\s*([a-zA-Z0-9_]+))?\Z"
)
_CALLOUT_BARE_EXPR_RE = re.compile(
    r"^([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\|\s*([a-zA-Z0-9_]+))?\Z"
)
_CALLOUT_DS_REF_RE = re.compile(
    r"\{\{\s*((?:base:)?[a-zA-Z_][a-zA-Z0-9_]*)(?:\[\s*\d+\s*\])?\.([a-zA-Z_][a-zA-Z0-9_]*)(?:\s*\|\s*[a-zA-Z0-9_]+)?\s*\}\}"
)

PARAM_SCOPES: frozenset[str] = frozenset({"global", "view"})
VIEW_MODES: frozenset[str] = frozenset({"blocks", "sandbox", "editorial"})
DATASET_KINDS: frozenset[str] = frozenset({"sql"})
LOCAL_CONTROL_TYPES: frozenset[str] = frozenset({"segmented", "pills", "select"})
NATIVE_CARDS: frozenset[str] = frozenset(f"sales_analytics:{m}" for m in STARTER_METRICS)
NATIVE_CARD_DISPLAYS: frozenset[str] = frozenset({"both", "chart", "table"})
NATIVE_CARD_LAYOUTS: frozenset[str] = frozenset({"auto", "stacked", "side_by_side"})
_NATIVE_LAYOUT_ALIASES: dict[str, str] = {
    "auto": "auto",
    "responsive": "auto",
    "default": "auto",
    "stack": "stacked",
    "stacked": "stacked",
    "vertical": "stacked",
    "rows": "stacked",
    "single": "stacked",
    "one_per_row": "stacked",
    "side_by_side": "side_by_side",
    "side-by-side": "side_by_side",
    "sidebyside": "side_by_side",
    "horizontal": "side_by_side",
    "columns": "side_by_side",
    "paired": "side_by_side",
    "two_up": "side_by_side",
}
NATIVE_BLOCK_KINDS: frozenset[str] = frozenset({"native_story", "native_kpi_strip", "native_card"})
EDITORIAL_VIZ_KINDS: frozenset[str] = frozenset({
    "bar",
    "line",
    "area",
    "funnel",
    "heatmap",
    "waterfall",
    "scatter",
    "combo",
    "kpi_strip",
    "geo_map",
    "table",
    "callout",
    "distribution",
    "dumbbell",
})
BLOCK_KINDS: frozenset[str] = frozenset({
    "kpi_strip",
    "geo_map",
    "funnel",
    "bar",
    "line",
    "area",
    "waterfall",
    "heatmap",
    "scatter",
    "combo",
    "distribution",
    "dumbbell",
    "table",
    "callout",
    "native_story",
    "native_kpi_strip",
    "native_card",
    "custom_sandbox",
    "editorial_html",
})
KPI_FORMATS: frozenset[str] = frozenset({
    "money",
    "signedMoney",
    "compactMoney",
    "compactSignedMoney",
    "pct",
    "pts",
    "multiple",
    "days",
    "integer",
    "count",
    "text",
    "number",
})
TABLE_FORMATS: frozenset[str] = KPI_FORMATS | frozenset({
    "deal_link",
    "badge",
    "date",
    "bar",
    "sparkline",
})
CALLOUT_FORMATS: frozenset[str] = KPI_FORMATS | frozenset({"date"})
TONE_VALUES: frozenset[str] = frozenset({"good", "moderate", "warn", "bad", "neutral", "info"})
COLOR_MAP_TOKENS: frozenset[str] = frozenset({"good", "bad", "moderate", "warn", "ink", "muted", "accent", "neutral"})
COLOR_SCALE_VALUES: frozenset[str] = frozenset({"neutral", "good", "diverging"})
DISTRIBUTION_MODES: frozenset[str] = frozenset({"auto", "histogram", "strip"})
DUMBBELL_SORTS: frozenset[str] = frozenset({"none", "delta_desc", "end_desc"})
CHART_SORTS: frozenset[str] = frozenset({"none", "value_desc", "value_asc", "label_asc", "label_desc"})
TABLE_SORT_DIRS: frozenset[str] = frozenset({"asc", "desc"})
TABLE_SORT_FIELD_SET: frozenset[str] = frozenset({"field", "dir"})
BLOCK_DENSITIES: frozenset[str] = frozenset({"comfortable", "compact", "spacious"})
BLOCK_DISPLAYS: frozenset[str] = NATIVE_CARD_DISPLAYS
NUMBER_FORMATS: frozenset[str] = frozenset({"auto", "compact", "exact", "percent", "integer"})
BLOCK_VARIANTS: frozenset[str] = frozenset({
    "default",
    "horizontal",
    "vertical",
    "stacked",
    "stacked_100",
    "grouped",
    "bullet",
    "stepped",
    "smooth",
    "ranked",
    "slope",
    "dot",
    "albers",
    "hex",
})
REFERENCE_LINE_FIELD_SET: frozenset[str] = frozenset({"value", "label"})
_COLOR_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}\Z", re.ASCII)
BAR_ORIENTATIONS: frozenset[str] = frozenset({"vertical", "horizontal"})
BAR_STACK_STRINGS: frozenset[str] = frozenset({"100%", "percent"})
TABLE_ALIGN_VALUES: frozenset[str] = frozenset({"left", "center", "right"})
GEO_MAP_IDS: tuple[str, ...] = (
    "us_states",
    "us_states_hex",
    "world",
    "europe",
    "canada",
    "north_america",
    "apac",
    "latam",
)
GEO_MAP_LAYOUTS: frozenset[str] = frozenset({"albers", "choropleth", "hex"})
COMMON_BLOCK_FIELDS: frozenset[str] = frozenset({
    "id",
    "kind",
    "span",
    "title",
    "subtitle",
    "dataset",
    "filter_by",
    "cross_filter",
    "deal_ids_col",
    "min_sample",
    "collapsible",
    "default_collapsed",
    "hidden",
    "density",
})
FORMATTABLE_BLOCK_KINDS: frozenset[str] = frozenset({
    "kpi_strip",
    "geo_map",
    "funnel",
    "bar",
    "line",
    "area",
    "waterfall",
    "heatmap",
    "scatter",
    "distribution",
    "dumbbell",
})
DISPLAYABLE_BLOCK_KINDS: frozenset[str] = frozenset({
    "geo_map",
    "funnel",
    "bar",
    "line",
    "area",
    "waterfall",
    "heatmap",
    "scatter",
    "combo",
    "distribution",
    "dumbbell",
    "native_card",
})
SORTABLE_CHART_KINDS: frozenset[str] = frozenset({"bar", "funnel", "heatmap"})
SHOW_VALUES_BLOCK_KINDS: frozenset[str] = frozenset({
    "bar",
    "line",
    "area",
    "waterfall",
    "funnel",
    "heatmap",
    "combo",
    "dumbbell",
})
NUMBER_FORMAT_BLOCK_KINDS: frozenset[str] = FORMATTABLE_BLOCK_KINDS | frozenset({"combo", "table"})
VARIANT_BLOCK_KINDS: frozenset[str] = frozenset({
    "bar",
    "line",
    "area",
    "funnel",
    "dumbbell",
    "distribution",
    "geo_map",
    "combo",
    "kpi_strip",
    "table",
})
COLOR_MAP_BLOCK_KINDS: frozenset[str] = frozenset({
    "scatter",
    "bar",
    "line",
    "area",
    "combo",
    "distribution",
    "dumbbell",
})
TOOLTIP_COLS_BLOCK_KINDS: frozenset[str] = frozenset({
    "geo_map",
    "funnel",
    "bar",
    "line",
    "area",
    "waterfall",
    "heatmap",
    "scatter",
    "combo",
    "distribution",
    "dumbbell",
})
AXIS_LABEL_BLOCK_KINDS: frozenset[str] = frozenset({
    "bar",
    "line",
    "area",
    "waterfall",
    "scatter",
    "combo",
    "distribution",
    "dumbbell",
})
DECIMALS_BLOCK_KINDS: frozenset[str] = NUMBER_FORMAT_BLOCK_KINDS
PALETTE_BLOCK_KINDS: frozenset[str] = frozenset({
    "geo_map",
    "funnel",
    "bar",
    "line",
    "area",
    "waterfall",
    "heatmap",
    "scatter",
    "combo",
    "distribution",
    "dumbbell",
})
BLOCK_KIND_FIELDS: dict[str, frozenset[str]] = {
    "kpi_strip": frozenset({"items", "format", "number_format", "decimals", "variant"}),
    "geo_map": frozenset({
        "map", "region_col", "value_col", "color_scale", "palette", "tooltip_cols", "mode", "layout",
        "format", "display", "number_format", "decimals", "variant",
    }),
    "funnel": frozenset({
        "stage_col", "value_col", "order_col", "count_col", "days_col", "tooltip_cols", "palette",
        "format", "display", "sort", "show_values", "number_format", "decimals", "variant",
    }),
    "bar": frozenset({
        "x", "y", "orientation", "series", "stack", "limit", "target", "target_col",
        "color_map", "palette", "tooltip_cols", "x_label", "y_label", "format",
        "display", "sort", "show_values", "number_format", "decimals", "variant",
    }),
    "line": frozenset({
        "x", "y", "series", "benchmark_col", "reference_line",
        "color_map", "palette", "tooltip_cols", "x_label", "y_label", "format",
        "display", "show_values", "number_format", "decimals", "variant",
    }),
    "area": frozenset({
        "x", "y", "series", "benchmark_col", "reference_line",
        "color_map", "palette", "tooltip_cols", "x_label", "y_label", "format",
        "display", "show_values", "number_format", "decimals", "variant",
    }),
    "waterfall": frozenset({
        "category_col", "step_col", "value_col", "type_col", "palette", "tooltip_cols", "x_label", "y_label",
        "format", "display", "show_values", "number_format", "decimals",
    }),
    "heatmap": frozenset({
        "x", "y", "value_col", "count_col", "color_scale", "palette", "tooltip_cols",
        "format", "display", "sort", "show_values", "number_format", "decimals",
    }),
    "scatter": frozenset({
        "x", "y", "size_col", "color_col", "label_col", "deal_id_col",
        "color_map", "palette", "tooltip_cols", "x_label", "y_label", "show_medians",
        "format", "display", "number_format", "decimals",
    }),
    "combo": frozenset({
        "x", "bar_y", "line_y", "color_map", "palette", "tooltip_cols", "x_label", "y_label", "y2_label",
        "display", "show_values", "number_format", "decimals", "variant",
    }),
    "distribution": frozenset({
        "value_col", "group_col", "bins", "mode", "color_map", "palette", "tooltip_cols",
        "x_label", "y_label", "label_col", "deal_id_col",
        "format", "display", "number_format", "decimals", "variant",
    }),
    "dumbbell": frozenset({
        "category_col", "start_col", "end_col", "start_label", "end_label",
        "sort", "color_map", "palette", "tooltip_cols", "x_label",
        "format", "display", "show_values", "number_format", "decimals", "variant",
    }),
    "table": frozenset({"columns", "search", "page_size", "limit", "summary_row", "sort", "number_format", "decimals", "variant"}),
    "callout": frozenset({"template", "tone"}),
    "native_story": frozenset({"show_signals", "show_recommendations", "show_assumptions", "show_calibration"}),
    "native_kpi_strip": frozenset({"kpis", "hidden_kpis"}),
    "native_card": frozenset({"card", "metric", "display", "layout"}),
    "custom_sandbox": frozenset({"html", "css", "js", "height", "datasets", "query_refs", "geo_packs"}),
    "editorial_html": frozenset({"html", "css", "height", "datasets", "query_refs", "geo_packs"}),
}
BLOCK_KIND_REQUIRED: dict[str, tuple[str, ...]] = {
    "kpi_strip": ("dataset (when items omitted or uses field)",),
    "geo_map": ("dataset", "map", "region_col", "value_col"),
    "funnel": ("dataset", "stage_col", "value_col"),
    "bar": ("dataset", "x", "y"),
    "line": ("dataset", "x", "y"),
    "area": ("dataset", "x", "y"),
    "waterfall": ("dataset", "category_col|step_col", "value_col", "type_col"),
    "heatmap": ("dataset", "x", "y", "value_col"),
    "scatter": ("dataset", "x", "y"),
    "combo": ("dataset", "x", "bar_y", "line_y"),
    "distribution": ("dataset", "value_col"),
    "dumbbell": ("dataset", "category_col", "start_col", "end_col"),
    "table": ("dataset", "columns"),
    "callout": ("template",),
    "native_story": (),
    "native_kpi_strip": (),
    "native_card": ("card|metric",),
    "custom_sandbox": ("html",),
    "editorial_html": ("html",),
}
KPI_ITEM_FIELD_SET: frozenset[str] = frozenset({
    "label",
    "field",
    "value",
    "format",
    "delta",
    "tone",
    "deal_ids_col",
    "sparkline",
    "hidden",
})
TABLE_COLUMN_FIELD_SET: frozenset[str] = frozenset({"field", "label", "format", "align"})
LOCAL_CONTROL_FIELD_SET: frozenset[str] = frozenset({"id", "type", "label", "default", "field", "options"})
LOCAL_CONTROL_OPTION_FIELD_SET: frozenset[str] = frozenset({"value", "label", "format"})
PATCH_SET_META_FIELDS: frozenset[str] = frozenset({"title", "summary", "when_to_use", "pipeline", "extends", "base_views"})
PATCH_OP_SHAPES: dict[str, str] = {
    "set_meta": '{"op":"set_meta","title?":str,"summary?":str,"when_to_use?":str,"pipeline?":str,"extends?":str,"base_views?":obj}',
    "set_config": '{"op":"set_config","config":obj|null,"replace?":bool}',
    "set_theme": '{"op":"set_theme","theme":obj|null}',
    "set_starter_metrics": '{"op":"set_starter_metrics","starter_metrics":[str]}',
    "upsert_param": '{"op":"upsert_param","param":{name,label,type,default?,options_query?,scope?,views?},"index?":int}',
    "remove_param": '{"op":"remove_param","name":str}',
    "upsert_query": '{"op":"upsert_query","name":str,"sql":str,"defaults?":obj}',
    "remove_query": '{"op":"remove_query","name":str}',
    "upsert_dataset": '{"op":"upsert_dataset","view_id":str,"dataset_id":str,"sql":str,"defaults?":obj,"kind?":"sql"}',
    "remove_dataset": '{"op":"remove_dataset","view_id":str,"dataset_id":str}',
    "upsert_view": '{"op":"upsert_view","view":{id,title,mode:"blocks"|"sandbox"|"editorial",datasets?,blocks?,local_controls?,params?,query_refs?,geo_packs?,html?,css?,js?,collapsible?},"index?":int}',
    "remove_view": '{"op":"remove_view","id":str}',
    "reorder_views": '{"op":"reorder_views","order":[view_id,...]}',
    "upsert_block": '{"op":"upsert_block","view_id":str,"block":{id,kind,...},"index?":int,"replace?":bool}',
    "patch_block": '{"op":"patch_block","view_id":str,"block_id":str,"patch":{...}}',
    "reorder_blocks": '{"op":"reorder_blocks","view_id":str,"order":[block_id,...]|"block_id":str,"index":int}',
    "flip_look": '{"op":"flip_look","view_id":str,"block_id":str,"type":"bar"|"line"|"area"|"funnel"|"heatmap"|"waterfall"|"table"|"kpi_strip"|"callout"|"us_map",...}',
    "add_recipe": '{"op":"add_recipe","view_id":str,"recipe":str,"block_id?":str,"title?":str,"subtitle?":str,"span?":int,"index?":int,"overrides?":obj}',
    "promote_native_card": '{"op":"promote_native_card","view_id":str,"block_id":str,"target_kind?":str,"patch?":obj}',
    "remove_block": '{"op":"remove_block","view_id":str,"block_id":str}',
    "upsert_workflow": '{"op":"upsert_workflow","workflow":{id,title,description,prompt_template,query_refs?,starter_metrics?,allowed_roles?,output_format?}}',
    "remove_workflow": '{"op":"remove_workflow","id":str}',
    "upsert_output": '{"op":"upsert_output","output":{id,title,source_type:"query"|"starter_metric",source_ref,description?,headline_template?}}',
    "remove_output": '{"op":"remove_output","id":str}',
    "upsert_scenario": '{"op":"upsert_scenario","scenario":{id,title,description?,config?,params?}}',
    "remove_scenario": '{"op":"remove_scenario","id":str}',
    "set_rules": '{"op":"set_rules","rules":[{id,label,step,enabled?,when,adjust,reason,owner,review_by?}]|null}',
    "upsert_rule": '{"op":"upsert_rule","rule":{id,label,step,enabled?,when,adjust,reason,owner,review_by?},"index?":int}',
    "remove_rule": '{"op":"remove_rule","id":str}',
    "set_slots": '{"op":"set_slots","slots":{slot_name:query_ref}|null,"replace?":bool}',
}
BASE_VIEWS_FIELD_SET: frozenset[str] = frozenset({
    "enabled",
    "hidden",
    "kpi_strip",
    "attention_strip",
    "story",
    "hidden_kpis",
})
OPTIONAL_SPEC_FIELDS: tuple[str, ...] = (
    "extends",
    "base_views",
    "theme",
    "when_to_use",
    "config",
    "outputs",
    "workflows",
    "scenarios",
    "rules",
    "slots",
)
SPEC_FIELDS: tuple[str, ...] = (
    "schema_version",
    "title",
    "summary",
    "parent",
    "pipeline",
    "params",
    "starter_metrics",
    "queries",
    "views",
    "extends",
    "base_views",
    "theme",
    "when_to_use",
    "config",
    "outputs",
    "workflows",
    "scenarios",
    "rules",
    "slots",
)
SPEC_FIELD_SET: frozenset[str] = frozenset(SPEC_FIELDS)
REQUIRED_DEFINITION_FIELD_SET: frozenset[str] = (
    (SPEC_FIELD_SET - frozenset(OPTIONAL_SPEC_FIELDS))
    | frozenset({"package", "version", "save_note"})
)
DEFINITION_FIELD_SET: frozenset[str] = SPEC_FIELD_SET | frozenset({
    "package",
    "version",
    "save_note",
})
PARAM_FIELD_SET: frozenset[str] = frozenset({"name", "label", "type", "default", "options_query", "scope", "views"})
QUERY_FIELD_SET: frozenset[str] = frozenset({"sql", "defaults"})
DATASET_FIELD_SET: frozenset[str] = frozenset({"kind", "sql", "defaults"})
VIEW_FIELD_SET: frozenset[str] = frozenset({
    "id",
    "title",
    "mode",
    "html",
    "css",
    "js",
    "blocks",
    "local_controls",
    "datasets",
    "query_refs",
    "params",
    "geo_packs",
    "hidden",
    "collapsible",
})
OUTPUT_FIELD_SET: frozenset[str] = frozenset({
    "id",
    "title",
    "source_type",
    "source_ref",
    "description",
    "headline_template",
})
WORKFLOW_FIELD_SET: frozenset[str] = frozenset({
    "id",
    "title",
    "description",
    "prompt_template",
    "query_refs",
    "starter_metrics",
    "allowed_roles",
    "output_format",
})
SCENARIO_FIELD_SET: frozenset[str] = frozenset({
    "id",
    "title",
    "description",
    "config",
    "params",
})
PATCH_OPS: frozenset[str] = frozenset({
    "set_meta",
    "set_config",
    "set_theme",
    "set_starter_metrics",
    "upsert_param",
    "remove_param",
    "upsert_query",
    "remove_query",
    "upsert_dataset",
    "remove_dataset",
    "upsert_view",
    "remove_view",
    "reorder_views",
    "upsert_block",
    "patch_block",
    "reorder_blocks",
    "flip_look",
    "add_recipe",
    "promote_native_card",
    "remove_block",
    "upsert_workflow",
    "remove_workflow",
    "upsert_output",
    "remove_output",
    "upsert_scenario",
    "remove_scenario",
    "set_rules",
    "upsert_rule",
    "remove_rule",
    "set_slots",
})

_INLINE_HANDLER_RE = re.compile(r"\bon[a-z]{2,20}\s*=", re.IGNORECASE)
_DISALLOWED_NET_RE = re.compile(r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource)\s*\(")


def _default_sql_validator(sql_text: str):
    from forkops_core.db.sql_query import validate_sql

    return validate_sql(sql_text)


def _has_disallowed_control(text: str, *, allow_newlines: bool = False) -> bool:
    for ch in text:
        code = ord(ch)
        if code < 32 or code == 127:
            if allow_newlines and ch in ("\n", "\t"):
                continue
            return True
    return False


def _clean_text(
    value: Any,
    *,
    field: str,
    max_len: int,
    allow_newlines: bool = False,
) -> str:
    if not isinstance(value, str):
        raise PackageError(f"{field} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise PackageError(f"{field} must be non-empty")
    if len(cleaned) > max_len:
        raise PackageError(f"{field} must be at most {max_len} characters")
    if _has_disallowed_control(cleaned, allow_newlines=allow_newlines):
        raise PackageError(f"{field} contains disallowed control characters")
    return cleaned


def validate_fork_name(name: Any) -> str:
    """Normalize and validate a user-authored Package v2 name, rejecting official names."""
    slug = package_name(name)
    if slug in OFFICIAL_RESERVED_NAMES:
        raise PackageError(
            "Choose a new workspace package name; official ForkOps package names are reserved"
        )
    return slug


def validate_param_value(name: str, param_type: str, value: Any) -> Any:
    """Validate a single parameter value against its declared Package v2 type."""
    if value is None:
        return None
    if param_type == "string":
        if not isinstance(value, str):
            raise PackageError(f"Parameter '{name}' must be a string")
        if len(value) > MAX_STRING_PARAM_CHARS:
            raise PackageError(f"Parameter '{name}' must be at most {MAX_STRING_PARAM_CHARS} characters")
        if "\x00" in value:
            raise PackageError(f"Parameter '{name}' contains a disallowed NUL byte")
        return value
    if param_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PackageError(f"Parameter '{name}' must be a number")
        if not math.isfinite(value):
            raise PackageError(f"Parameter '{name}' must be a finite number")
        return value
    if param_type == "boolean":
        if not isinstance(value, bool):
            raise PackageError(f"Parameter '{name}' must be a boolean")
        return value
    if param_type == "date":
        if not isinstance(value, str) or not DATE_RE.fullmatch(value):
            raise PackageError(f"Parameter '{name}' must be an ISO date (YYYY-MM-DD)")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise PackageError(f"Parameter '{name}' must be a valid calendar date (YYYY-MM-DD)") from None
        return value
    if param_type == "period":
        if not isinstance(value, str):
            raise PackageError(f"Parameter '{name}' must be a fiscal period string (e.g. FY27 Q4)")
        try:
            period_bounds(value)
        except ValueError as exc:
            raise PackageError(f"Parameter '{name}' is not a valid fiscal period: {exc}") from None
        return value
    raise PackageError(f"Unsupported parameter type '{param_type}'")


def _validate_default_literal(query_name: str, param_name: str, value: Any, *, allow_list: bool = True) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PackageError(f"Query '{query_name}' default '{param_name}' must be a finite number")
        return value
    if isinstance(value, str):
        if "\x00" in value or len(value) > MAX_STRING_PARAM_CHARS:
            raise PackageError(f"Query '{query_name}' default '{param_name}' is an invalid string")
        return value
    if allow_list and isinstance(value, list):
        return [_validate_default_literal(query_name, param_name, item, allow_list=False) for item in value]
    raise PackageError(f"Query '{query_name}' default '{param_name}' has an unsupported value type")


def _validate_metric_id_list(raw: Any, *, field: str) -> list[str]:
    if not isinstance(raw, list):
        raise PackageError(f"{field} must be a list of starter metric IDs")
    result: list[str] = []
    seen: set[str] = set()
    for metric in raw:
        if not isinstance(metric, str) or metric not in STARTER_METRIC_SET:
            raise PackageError(
                f"Unknown starter metric {metric!r} in {field}; allowed: {', '.join(STARTER_METRICS)}"
            )
        if metric in seen:
            raise PackageError(f"Duplicate starter metric '{metric}' in {field}")
        seen.add(metric)
        result.append(metric)
    return result


def _validate_base_views(raw: Any, *, extends: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    if extends is None:
        raise PackageError("base_views is only allowed when extends is set (e.g. 'sales_analytics@v1')")
    if not isinstance(raw, Mapping):
        raise PackageError("base_views must be an object")
    extra = sorted(set(raw.keys()) - BASE_VIEWS_FIELD_SET)
    if extra:
        raise PackageError(
            f"Unknown field(s) in base_views: {', '.join(extra)}; "
            f"allowed: {', '.join(sorted(BASE_VIEWS_FIELD_SET))}"
        )

    canonical: dict[str, Any] = {}
    if raw.get("enabled") is not None:
        canonical["enabled"] = _validate_metric_id_list(raw["enabled"], field="base_views.enabled")
    if raw.get("hidden") is not None:
        canonical["hidden"] = _validate_metric_id_list(raw["hidden"], field="base_views.hidden")
    if "enabled" in canonical and "hidden" in canonical:
        overlap = sorted(set(canonical["enabled"]) & set(canonical["hidden"]))
        if overlap:
            raise PackageError(
                f"base_views metric(s) cannot be both enabled and hidden: {', '.join(overlap)}"
            )
    for flag in ("kpi_strip", "attention_strip", "story"):
        if raw.get(flag) is not None:
            if not isinstance(raw[flag], bool):
                raise PackageError(f"base_views.{flag} must be a boolean")
            canonical[flag] = raw[flag]
    if raw.get("hidden_kpis") is not None:
        raw_kpis = raw["hidden_kpis"]
        if not isinstance(raw_kpis, list):
            raise PackageError("base_views.hidden_kpis must be a list of KPI IDs")
        seen_kpis: set[str] = set()
        clean_kpis: list[str] = []
        for kpi_id in raw_kpis:
            if not isinstance(kpi_id, str) or kpi_id not in BASE_KPI_ID_SET:
                raise PackageError(
                    f"Unknown KPI id {kpi_id!r} in base_views.hidden_kpis; "
                    f"allowed: {', '.join(BASE_KPI_IDS)}"
                )
            if kpi_id in seen_kpis:
                raise PackageError(f"Duplicate KPI id '{kpi_id}' in base_views.hidden_kpis")
            seen_kpis.add(kpi_id)
            clean_kpis.append(kpi_id)
        if clean_kpis:
            canonical["hidden_kpis"] = clean_kpis
    return canonical


def _validate_config_value(value: Any, *, depth: int, counter: list[int], path: str) -> Any:
    counter[0] += 1
    if depth > MAX_CONFIG_DEPTH:
        raise PackageError(f"config exceeds maximum nesting depth ({MAX_CONFIG_DEPTH}) at {path}")
    if counter[0] > MAX_CONFIG_VALUES:
        raise PackageError(f"config exceeds maximum value count ({MAX_CONFIG_VALUES})")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if abs(value) > 9_007_199_254_740_991:
            raise PackageError(f"config integer at {path} must fit safe JSON integer range")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PackageError(f"config number at {path} must be finite")
        return value
    if isinstance(value, str):
        if len(value) > 1024 or _has_disallowed_control(value, allow_newlines=True):
            raise PackageError(f"config string at {path} is too long or contains disallowed control characters")
        return value
    if isinstance(value, list):
        return [
            _validate_config_value(item, depth=depth + 1, counter=counter, path=f"{path}[{idx}]")
            for idx, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k or len(k) > 64 or _has_disallowed_control(k):
                raise PackageError(f"config key at {path} must be a clean string (1-64 chars)")
            out[k] = _validate_config_value(v, depth=depth + 1, counter=counter, path=f"{path}.{k}")
        return out
    raise PackageError(f"config value at {path} has unsupported type")


def _validate_config(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise PackageError("config must be an object")
    if not raw:
        return None
    canonical = _validate_config_value(raw, depth=0, counter=[0], path="config")
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_CONFIG_BYTES:
        raise PackageError(f"config exceeds the {MAX_CONFIG_BYTES // 1024} KiB limit")
    return canonical


def _validate_outputs(
    raw: Any,
    *,
    queries: Mapping[str, Any],
) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise PackageError("outputs must be a list")
    if not raw:
        return None
    if len(raw) > MAX_OUTPUTS:
        raise PackageError(f"Package v2 supports at most {MAX_OUTPUTS} declared outputs")

    outputs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise PackageError(f"outputs[{idx}] must be an object")
        extra = sorted(set(item.keys()) - OUTPUT_FIELD_SET)
        if extra:
            raise PackageError(
                f"Unknown field(s) in outputs[{idx}]: {', '.join(extra)}; "
                f"allowed: {', '.join(sorted(OUTPUT_FIELD_SET))}"
            )
        oid = item.get("id")
        if not isinstance(oid, str) or not VIEW_ID_RE.fullmatch(oid):
            raise PackageError(f"outputs[{idx}].id must be a lowercase slug identifier")
        if oid in seen_ids:
            raise PackageError(f"Duplicate output id '{oid}'")
        seen_ids.add(oid)
        otitle = _clean_text(item.get("title"), field=f"outputs[{idx}].title", max_len=MAX_LABEL_CHARS)
        stype = item.get("source_type")
        if not isinstance(stype, str) or stype not in OUTPUT_SOURCE_TYPES:
            raise PackageError(
                f"Output '{oid}' source_type must be one of: {', '.join(sorted(OUTPUT_SOURCE_TYPES))}"
            )
        sref = item.get("source_ref")
        if not isinstance(sref, str) or not sref.strip():
            raise PackageError(f"Output '{oid}' requires a non-empty source_ref")
        sref = sref.strip()
        if stype == "query" and sref not in queries:
            raise PackageError(f"Output '{oid}' references undeclared query '{sref}'")
        if stype == "starter_metric" and sref not in STARTER_METRIC_SET:
            raise PackageError(
                f"Output '{oid}' references unknown starter_metric '{sref}'; allowed: {', '.join(STARTER_METRICS)}"
            )
        entry: dict[str, Any] = {
            "id": oid,
            "title": otitle,
            "source_type": stype,
            "source_ref": sref,
        }
        if item.get("description") is not None:
            entry["description"] = _clean_text(
                item["description"],
                field=f"outputs[{idx}].description",
                max_len=MAX_SUMMARY_CHARS,
                allow_newlines=True,
            )
        if item.get("headline_template") is not None:
            entry["headline_template"] = _clean_text(
                item["headline_template"],
                field=f"outputs[{idx}].headline_template",
                max_len=200,
            )
        outputs.append(entry)
    return outputs


def _validate_workflows(
    raw: Any,
    *,
    queries: Mapping[str, Any],
    views: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise PackageError("workflows must be a list")
    if not raw:
        return None
    if len(raw) > MAX_WORKFLOWS:
        raise PackageError(f"Package v2 supports at most {MAX_WORKFLOWS} workflows")

    qualified_datasets: dict[str, Any] = {}
    bare_sources: dict[str, list[str]] = {}
    for qname in queries:
        bare_sources.setdefault(str(qname), []).append("package.queries")
    for v in views:
        if not isinstance(v, Mapping):
            continue
        vid = v.get("id")
        for ds_name, ds_def in (v.get("datasets") or {}).items():
            if isinstance(vid, str) and vid:
                qualified_datasets[f"{vid}.{ds_name}"] = ds_def
            bare_sources.setdefault(str(ds_name), []).append(f"views.{vid}.datasets")

    workflows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise PackageError(f"workflows[{idx}] must be an object")
        extra = sorted(set(item.keys()) - WORKFLOW_FIELD_SET)
        if extra:
            raise PackageError(
                f"Unknown field(s) in workflows[{idx}]: {', '.join(extra)}; "
                f"allowed: {', '.join(sorted(WORKFLOW_FIELD_SET))}"
            )
        wid = item.get("id")
        if not isinstance(wid, str) or not VIEW_ID_RE.fullmatch(wid):
            raise PackageError(f"workflows[{idx}].id must be a lowercase slug identifier")
        if wid in seen_ids:
            raise PackageError(f"Duplicate workflow id '{wid}'")
        seen_ids.add(wid)
        wtitle = _clean_text(item.get("title"), field=f"workflows[{idx}].title", max_len=MAX_LABEL_CHARS)
        wdesc = _clean_text(
            item.get("description"),
            field=f"workflows[{idx}].description",
            max_len=MAX_SUMMARY_CHARS,
            allow_newlines=True,
        )
        wprompt = _clean_text(
            item.get("prompt_template"),
            field=f"workflows[{idx}].prompt_template",
            max_len=MAX_WORKFLOW_PROMPT_CHARS,
            allow_newlines=True,
        )

        raw_qrefs = item.get("query_refs")
        if raw_qrefs is None:
            query_refs: list[str] = []
        else:
            if not isinstance(raw_qrefs, list):
                raise PackageError(f"Workflow '{wid}' query_refs must be a list of query names")
            query_refs = []
            seen_qr: set[str] = set()
            _wf_hint = (
                f"Hint: Update or remove workflow '{wid}' via upsert_workflow or remove_workflow "
                "when removing its bound query or view."
            )
            for qref in raw_qrefs:
                if not isinstance(qref, str) or not qref:
                    raise PackageError(f"Workflow '{wid}' references undeclared query {qref!r}. {_wf_hint}")
                if "." in qref:
                    if qref not in qualified_datasets:
                        raise PackageError(f"Workflow '{wid}' references undeclared query {qref!r}. {_wf_hint}")
                else:
                    origins = bare_sources.get(qref)
                    if not origins:
                        raise PackageError(f"Workflow '{wid}' references undeclared query {qref!r}. {_wf_hint}")
                    if len(origins) > 1:
                        raise PackageError(
                            f"Workflow '{wid}' query_ref {qref!r} is ambiguous across {', '.join(origins)}; "
                            f"qualify view datasets as '<view_id>.{qref}'"
                        )
                if qref not in seen_qr:
                    seen_qr.add(qref)
                    query_refs.append(qref)

        raw_sm = item.get("starter_metrics")
        starter_metrics = (
            []
            if raw_sm is None
            else _validate_metric_id_list(raw_sm, field=f"workflows[{idx}].starter_metrics")
        )

        raw_roles = item.get("allowed_roles")
        if raw_roles is None:
            allowed_roles = ["owner", "viewer"]
        else:
            if not isinstance(raw_roles, list) or not raw_roles:
                raise PackageError(f"Workflow '{wid}' allowed_roles must be a non-empty list")
            allowed_roles = []
            seen_r: set[str] = set()
            for role in raw_roles:
                if not isinstance(role, str) or role not in WORKFLOW_ROLES:
                    raise PackageError(f"Workflow '{wid}' has invalid role {role!r}; allowed: owner, viewer")
                if role not in seen_r:
                    seen_r.add(role)
                    allowed_roles.append(role)

        raw_fmt = item.get("output_format")
        if raw_fmt is None:
            output_format = "brief"
        else:
            if not isinstance(raw_fmt, str) or raw_fmt not in WORKFLOW_OUTPUT_FORMATS:
                raise PackageError(
                    f"Workflow '{wid}' output_format must be one of: {', '.join(sorted(WORKFLOW_OUTPUT_FORMATS))}"
                )
            output_format = raw_fmt

        workflows.append({
            "id": wid,
            "title": wtitle,
            "description": wdesc,
            "prompt_template": wprompt,
            "query_refs": query_refs,
            "starter_metrics": starter_metrics,
            "allowed_roles": allowed_roles,
            "output_format": output_format,
        })
    return workflows


def _validate_scenarios(raw_scenarios: Any) -> list[dict[str, Any]] | None:
    if raw_scenarios is None:
        return None
    if not isinstance(raw_scenarios, list):
        raise PackageError("scenarios must be a list of scenario definitions")
    if len(raw_scenarios) > MAX_SCENARIOS:
        raise PackageError(f"Package v2 supports at most {MAX_SCENARIOS} named scenarios")
    if not raw_scenarios:
        return None
    scenarios: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_scenarios):
        if not isinstance(item, Mapping):
            raise PackageError(f"scenarios[{idx}] must be an object")
        extra = sorted(set(item.keys()) - SCENARIO_FIELD_SET)
        if extra:
            raise PackageError(
                f"Unknown field(s) in scenarios[{idx}]: {', '.join(extra)}; "
                f"allowed: {', '.join(sorted(SCENARIO_FIELD_SET))}"
            )
        sid = item.get("id")
        if not isinstance(sid, str) or not VIEW_ID_RE.fullmatch(sid):
            raise PackageError(f"scenarios[{idx}].id must be a lowercase slug identifier")
        if sid in seen_ids:
            raise PackageError(f"Duplicate scenario id '{sid}'")
        seen_ids.add(sid)
        stitle = _clean_text(item.get("title"), field=f"scenarios[{idx}].title", max_len=MAX_LABEL_CHARS)
        entry: dict[str, Any] = {"id": sid, "title": stitle}
        if item.get("description") is not None:
            entry["description"] = _clean_text(
                item["description"],
                field=f"scenarios[{idx}].description",
                max_len=MAX_SUMMARY_CHARS,
            )
        if item.get("config") is not None:
            sc_cfg = _validate_config(item["config"])
            if sc_cfg is not None:
                entry["config"] = sc_cfg
        if item.get("params") is not None:
            if not isinstance(item["params"], Mapping):
                raise PackageError(f"Scenario '{sid}' params must be an object")
            entry["params"] = deepcopy(dict(item["params"]))
        scenarios.append(entry)
    return scenarios


def apply_scenario(
    spec: Mapping[str, Any],
    *,
    scenario_id: str | None = None,
    config_overrides: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Merge a named scenario and/or ad-hoc config_overrides onto a canonical Package v2 spec."""
    effective_spec = deepcopy(dict(spec))
    effective_params = dict(params) if isinstance(params, Mapping) else {}
    active_scenario: dict[str, Any] | None = None

    scenarios = effective_spec.get("scenarios") or []
    if scenario_id is not None:
        if not isinstance(scenario_id, str) or not scenario_id.strip():
            raise PackageError("scenario must be a non-empty scenario id")
        matched = next((s for s in scenarios if s["id"] == scenario_id.strip()), None)
        if matched is None:
            avail = ", ".join(s["id"] for s in scenarios) or "none"
            raise PackageError(f"Unknown scenario {scenario_id!r}; available scenarios: {avail}")
        active_scenario = deepcopy(matched)
        merged_cfg = deepcopy(effective_spec.get("config") or {})
        if isinstance(matched.get("config"), Mapping):
            merged_cfg = deep_merge_config(merged_cfg, matched["config"])
        effective_spec["config"] = merged_cfg or None
        if isinstance(matched.get("params"), Mapping):
            scen_params = deepcopy(matched["params"])
            scen_params.update(effective_params)
            effective_params = scen_params

    if config_overrides is not None:
        validated_overrides = _validate_config(config_overrides)
        if validated_overrides:
            merged_cfg = deepcopy(effective_spec.get("config") or {})
            merged_cfg = deep_merge_config(merged_cfg, validated_overrides)
            effective_spec["config"] = merged_cfg

    return effective_spec, effective_params, active_scenario


_ED_DISALLOWED_HTML_TAG_RE = re.compile(
    r"<\s*(?:script|style|meta|base|iframe|object|embed|link)\b",
    re.IGNORECASE,
)
_ED_INLINE_HANDLER_RE = re.compile(r"\bon[a-z]{2,45}\s*=", re.IGNORECASE)
_ED_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_ED_CSS_ESCAPE_RE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|([^\r\n\f])|(?:\r\n|[\r\n\f]))")
_ED_CSS_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
_ED_CSS_STYLE_CLOSE_RE = re.compile(r"</\s*style\b", re.IGNORECASE)
_ED_JAVASCRIPT_URI_RE = re.compile(r"\bjavascript\s*:", re.IGNORECASE)
_ED_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`<>)]+", re.IGNORECASE)
_ED_XMLNS_ATTR_RE = re.compile(r"\bxmlns(?::[a-zA-Z0-9_-]+)?\s*=\s*['\"]?\Z", re.IGNORECASE)
_ED_PROTO_REL_HTML_RE = re.compile(
    r"\b(?:src|href|action|poster|data)\s*=\s*(?:['\"]\s*//|//)[a-zA-Z0-9.-]+"
    r"|\bsrcset\s*=\s*[\"']?[^\"'>]*//[a-zA-Z0-9.-]+",
    re.IGNORECASE,
)
_ED_PROTO_REL_CSS_RE = re.compile(r"url\(\s*['\"]?\s*//[a-zA-Z0-9.-]+", re.IGNORECASE)
_ED_ALLOWED_XMLNS_URLS = frozenset({
    "http://www.w3.org/2000/svg",
    "http://www.w3.org/1999/xlink",
    "http://www.w3.org/1999/xhtml",
})
_EDITORIAL_TAG_NAMES = frozenset({"fo-viz", "fo-val", "fo-table"})


def _decode_css_escapes_for_security(css: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        hex_digits = match.group(1)
        if hex_digits is not None:
            cp = int(hex_digits, 16)
            if cp == 0 or cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                return "\ufffd"
            return chr(cp)
        lit = match.group(2)
        return lit if lit is not None else ""

    return _ED_CSS_ESCAPE_RE.sub(_repl, css)


def _check_html_css_external_urls(text: str, *, label: str, kind: str) -> None:
    if _ED_JAVASCRIPT_URI_RE.search(text):
        raise PackageError(f"{label} {kind} contains a javascript: URI blocked by strict CSP.")
    for m in _ED_HTTP_URL_RE.finditer(text):
        url = m.group(0)
        norm_url = url.rstrip("/").lower()
        in_xmlns_attr = kind == "HTML" and _ED_XMLNS_ATTR_RE.search(text[: m.start()]) is not None
        if norm_url in _ED_ALLOWED_XMLNS_URLS and in_xmlns_attr:
            continue
        raise PackageError(
            f"{label} {kind} references external URL '{url}' blocked by strict CSP connect-src 'none'."
        )


def validate_html_css_security(html: str, css: str = "", *, label: str) -> None:
    """Enforce Gate 3 HTML & CSS strict-CSP security checks without running JS checks."""
    html_unescaped = html_lib.unescape(html)
    for html_variant in (html, html_unescaped) if html_unescaped != html else (html,):
        if _ED_INLINE_HANDLER_RE.search(html_variant):
            raise PackageError(
                f"{label} HTML contains an inline on*= event handler attribute blocked by strict CSP."
            )
        if _ED_DISALLOWED_HTML_TAG_RE.search(html_variant):
            raise PackageError(
                f"{label} HTML uses a disallowed active tag (<script>, <style>, <meta>, <base>, <iframe>, <object>, <embed>, or <link>) blocked by strict CSP."
            )
        _check_html_css_external_urls(html_variant, label=label, kind="HTML")
        if _ED_PROTO_REL_HTML_RE.search(html_variant) or _ED_PROTO_REL_CSS_RE.search(html_variant):
            raise PackageError(
                f"{label} HTML references a protocol-relative external URL blocked by strict CSP connect-src 'none'."
            )
        if _ED_CSS_IMPORT_RE.search(html_variant):
            raise PackageError(
                f"{label} HTML uses @import, which is blocked by strict CSP."
            )

    if css.strip():
        css_decoded = _decode_css_escapes_for_security(css)
        for css_variant in (css, css_decoded) if css_decoded != css else (css,):
            if _ED_CSS_STYLE_CLOSE_RE.search(css_variant):
                raise PackageError(f"{label} CSS contains '</style' which is disallowed.")
            css_nc = _ED_CSS_COMMENT_RE.sub(" ", css_variant)
            if _ED_CSS_IMPORT_RE.search(css_nc):
                raise PackageError(f"{label} CSS uses @import, which is blocked by strict CSP.")
            _check_html_css_external_urls(css_nc, label=label, kind="CSS")
            if _ED_PROTO_REL_CSS_RE.search(css_nc):
                raise PackageError(
                    f"{label} CSS references a protocol-relative external URL blocked by strict CSP connect-src 'none'."
                )


class _EditorialHTMLParser(HTMLParser):
    """Lightweight stdlib HTMLParser collecting declarative <fo-viz>, <fo-val>, and <fo-table> tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in _EDITORIAL_TAG_NAMES:
            attr_map: dict[str, str] = {}
            for k, v in attrs:
                if k:
                    attr_map[k.lower()] = "" if v is None else v
            self.tags.append((tag_l, attr_map))


def _parse_editorial_tags(html: str) -> list[tuple[str, dict[str, str]]]:
    if not isinstance(html, str) or "<" not in html:
        return []
    parser = _EditorialHTMLParser()
    parser.feed(html)
    parser.close()
    return parser.tags


def extract_editorial_tag_refs(html: Any) -> dict[str, Any]:
    """Extract dataset, starter_metric, geo_pack, and deal-id column references from editorial HTML tags."""
    datasets: list[str] = []
    seen_ds: set[str] = set()
    starter_metrics: list[str] = []
    seen_sm: set[str] = set()
    geo_packs: list[str] = []
    seen_gp: set[str] = set()
    deal_cols_by_dataset: dict[str, list[str]] = {}

    if not isinstance(html, str) or not html:
        return {
            "datasets": datasets,
            "starter_metrics": starter_metrics,
            "geo_packs": geo_packs,
            "deal_cols_by_dataset": deal_cols_by_dataset,
        }

    def _add_ds(val: str) -> None:
        cleaned = val.strip()
        if cleaned and cleaned not in seen_ds:
            seen_ds.add(cleaned)
            datasets.append(cleaned)

    def _add_gp(val: Any) -> None:
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and cleaned not in seen_gp:
                seen_gp.add(cleaned)
                geo_packs.append(cleaned)

    def _add_deal_col(ds_ref: str, col_val: Any) -> None:
        if ds_ref and isinstance(col_val, str) and col_val.strip():
            cols = deal_cols_by_dataset.setdefault(ds_ref, [])
            c = col_val.strip()
            if c not in cols:
                cols.append(c)

    for tag_name, attrs in _parse_editorial_tags(html):
        ds_attr = (attrs.get("dataset") or "").strip()
        q_attr = (attrs.get("query") or "").strip()
        primary_ref = ds_attr or q_attr
        if ds_attr:
            _add_ds(ds_attr)
        if q_attr:
            _add_ds(q_attr)
        if tag_name == "fo-val":
            sm_attr = (attrs.get("starter-metric") or attrs.get("starter_metric") or "").strip()
            if sm_attr and sm_attr in STARTER_METRIC_SET and sm_attr not in seen_sm:
                seen_sm.add(sm_attr)
                starter_metrics.append(sm_attr)
        cfg_obj: dict[str, Any] = {}
        raw_cfg = attrs.get("config")
        if raw_cfg and raw_cfg.strip():
            try:
                parsed = json.loads(raw_cfg)
                if isinstance(parsed, dict):
                    cfg_obj = parsed
            except Exception:
                cfg_obj = {}
        if tag_name == "fo-viz":
            _add_gp(attrs.get("map"))
            _add_gp(cfg_obj.get("map"))
        if tag_name in {"fo-viz", "fo-table"} and primary_ref:
            for dkey in ("deal-ids-col", "deal_ids_col", "deal-id-col", "deal_id_col"):
                _add_deal_col(primary_ref, attrs.get(dkey))
            for dkey in ("deal_ids_col", "deal_id_col"):
                _add_deal_col(primary_ref, cfg_obj.get(dkey))

    return {
        "datasets": datasets,
        "starter_metrics": starter_metrics,
        "geo_packs": geo_packs,
        "deal_cols_by_dataset": deal_cols_by_dataset,
    }


def _validate_editorial_tags(
    html: str,
    *,
    view_id: str,
    label: str,
    available_datasets: set[str],
    available_queries: set[str],
    available_starter_metrics: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Validate every declarative <fo-viz>, <fo-val>, and <fo-table> tag in editorial HTML."""
    del view_id  # Included in `label` for consistent caller diagnostics.
    all_available = sorted(available_datasets | available_queries)
    avail_str = ", ".join(all_available) if all_available else "none"

    def _check_dataset_ref(ref_val: str, *, tag_name: str, attr_name: str) -> None:
        if ref_val in available_datasets or ref_val in available_queries:
            return
        if ref_val in BASE_DATASET_IDS:
            metric_nm = ref_val.split(":", 1)[1]
            raise PackageError(
                f"{label} <{tag_name}> {attr_name}='{ref_val}' references built-in dataset '{ref_val}', "
                f"which requires extends='sales_analytics@v1' or '{metric_nm}' in starter_metrics."
            )
        raise PackageError(
            f"{label} <{tag_name}> references undeclared {attr_name} '{ref_val}'. "
            f"Available datasets/queries: {avail_str}."
        )

    for tag_name, attrs in _parse_editorial_tags(html):
        ds_attr = (attrs.get("dataset") or "").strip()
        q_attr = (attrs.get("query") or "").strip()

        if tag_name == "fo-viz":
            raw_kind = (attrs.get("kind") or "").strip().lower()
            if not raw_kind or raw_kind not in EDITORIAL_VIZ_KINDS:
                raise PackageError(
                    f"{label} <fo-viz> has invalid or missing kind {raw_kind!r}; "
                    f"allowed kinds: {', '.join(sorted(EDITORIAL_VIZ_KINDS))}."
                )
            if not ds_attr and not q_attr:
                raise PackageError(
                    f"{label} <fo-viz kind='{raw_kind}'> must specify a 'dataset' or 'query' attribute. "
                    f"Available datasets/queries: {avail_str}."
                )
            if ds_attr:
                _check_dataset_ref(ds_attr, tag_name="fo-viz", attr_name="dataset")
            if q_attr:
                _check_dataset_ref(q_attr, tag_name="fo-viz", attr_name="query")
            raw_cfg = attrs.get("config")
            if raw_cfg is not None and raw_cfg.strip():
                try:
                    parsed_cfg = json.loads(raw_cfg)
                except json.JSONDecodeError as exc:
                    raise PackageError(
                        f"{label} <fo-viz kind='{raw_kind}'> has invalid JSON in 'config' attribute: {exc.msg}."
                    ) from None
                if not isinstance(parsed_cfg, dict):
                    raise PackageError(
                        f"{label} <fo-viz kind='{raw_kind}'> 'config' attribute must be a JSON object."
                    )

        elif tag_name == "fo-val":
            sm_attr = (attrs.get("starter-metric") or attrs.get("starter_metric") or "").strip()
            if not ds_attr and not q_attr and not sm_attr:
                raise PackageError(
                    f"{label} <fo-val> must specify 'dataset', 'query', or 'starter-metric'. "
                    f"Available datasets/queries: {avail_str}."
                )
            if ds_attr:
                _check_dataset_ref(ds_attr, tag_name="fo-val", attr_name="dataset")
            if q_attr:
                _check_dataset_ref(q_attr, tag_name="fo-val", attr_name="query")
            if sm_attr:
                if sm_attr not in STARTER_METRIC_SET:
                    raise PackageError(
                        f"{label} <fo-val> has unknown starter-metric '{sm_attr}'; "
                        f"allowed: {', '.join(STARTER_METRICS)}."
                    )
                if available_starter_metrics is not None and sm_attr not in available_starter_metrics:
                    raise PackageError(
                        f"{label} <fo-val> references starter-metric '{sm_attr}', "
                        f"which requires extends='sales_analytics@v1' or '{sm_attr}' in starter_metrics."
                    )
            col_attr = (attrs.get("col") or attrs.get("field") or "").strip()
            if not col_attr:
                raise PackageError(
                    f"{label} <fo-val> must specify a non-empty 'col' (or 'field') attribute."
                )

        elif tag_name == "fo-table":
            if not ds_attr and not q_attr:
                raise PackageError(
                    f"{label} <fo-table> must specify a 'dataset' or 'query' attribute. "
                    f"Available datasets/queries: {avail_str}."
                )
            if ds_attr:
                _check_dataset_ref(ds_attr, tag_name="fo-table", attr_name="dataset")
            if q_attr:
                _check_dataset_ref(q_attr, tag_name="fo-table", attr_name="query")
            raw_cfg = attrs.get("config")
            if raw_cfg is not None and raw_cfg.strip():
                try:
                    parsed_cfg = json.loads(raw_cfg)
                except json.JSONDecodeError as exc:
                    raise PackageError(
                        f"{label} <fo-table> has invalid JSON in 'config' attribute: {exc.msg}."
                    ) from None
                if not isinstance(parsed_cfg, dict):
                    raise PackageError(
                        f"{label} <fo-table> 'config' attribute must be a JSON object."
                    )

    return extract_editorial_tag_refs(html)


def view_mode(view: Mapping[str, Any]) -> str:
    """Return effective view mode ('blocks', 'sandbox', or 'editorial') for a Package v2 view."""
    raw = view.get("mode")
    if isinstance(raw, str) and raw in VIEW_MODES:
        return raw
    if "blocks" in view and view["blocks"] is not None:
        return "blocks"
    return "sandbox"


def param_scope(param: Mapping[str, Any]) -> str:
    """Return effective parameter scope ('global' or 'view') for a Package v2 param."""
    raw = param.get("scope")
    if isinstance(raw, str) and raw in PARAM_SCOPES:
        return raw
    return "global"


def infer_param_views(
    spec: Mapping[str, Any],
    *,
    sql_validator: Callable[[str], Any] | None = None,
) -> dict[str, list[str]]:
    """Resolve view IDs associated with each parameter (explicit `views` or inferred from dataset SQL placeholders)."""
    validator = sql_validator or _default_sql_validator
    pkg_queries = spec.get("queries") or {}
    pkg_query_params: dict[str, set[str]] = {}
    for qname, qdef in pkg_queries.items():
        if isinstance(qdef, Mapping) and isinstance(qdef.get("sql"), str):
            try:
                pkg_query_params[qname] = set(validator(qdef["sql"]).parameters)
            except Exception:
                pkg_query_params[qname] = set()

    view_used_params: dict[str, set[str]] = {}
    view_order: list[str] = []
    for view in spec.get("views") or []:
        if not isinstance(view, Mapping) or not isinstance(view.get("id"), str):
            continue
        vid = view["id"]
        view_order.append(vid)
        used: set[str] = {str(p) for p in (view.get("params") or []) if isinstance(p, str)}
        view_datasets = view.get("datasets") or {}
        view_query_refs = view.get("query_refs") or []
        for ds_def in view_datasets.values():
            if isinstance(ds_def, Mapping) and isinstance(ds_def.get("sql"), str):
                try:
                    used.update(validator(ds_def["sql"]).parameters)
                except Exception:
                    pass
        for qref in view_query_refs:
            if isinstance(qref, str) and qref in pkg_query_params:
                used.update(pkg_query_params[qref])
        if view_mode(view) == "sandbox" and not view_datasets and not view_query_refs:
            for q_params in pkg_query_params.values():
                used.update(q_params)
        elif view_mode(view) == "editorial":
            for ds_ref in extract_editorial_tag_refs(view.get("html"))["datasets"]:
                if ds_ref not in view_datasets and ds_ref in pkg_query_params:
                    used.update(pkg_query_params[ds_ref])
        for blk in view.get("blocks") or []:
            if not isinstance(blk, Mapping):
                continue
            ds = blk.get("dataset")
            if isinstance(ds, str) and ds not in view_datasets and ds in pkg_query_params:
                used.update(pkg_query_params[ds])
            for ds_item in blk.get("datasets") or []:
                if isinstance(ds_item, str) and ds_item not in view_datasets and ds_item in pkg_query_params:
                    used.update(pkg_query_params[ds_item])
            for qref in blk.get("query_refs") or []:
                if isinstance(qref, str) and qref in pkg_query_params:
                    used.update(pkg_query_params[qref])
            if blk.get("kind") == "callout":
                tpl = blk.get("template")
                if isinstance(tpl, str) and tpl:
                    for ds_ref, _col_name in _CALLOUT_DS_REF_RE.findall(tpl):
                        if ds_ref not in view_datasets and ds_ref in pkg_query_params:
                            used.update(pkg_query_params[ds_ref])
            elif blk.get("kind") == "editorial_html":
                for ds_ref in extract_editorial_tag_refs(blk.get("html"))["datasets"]:
                    if ds_ref not in view_datasets and ds_ref in pkg_query_params:
                        used.update(pkg_query_params[ds_ref])
        view_used_params[vid] = used

    result: dict[str, list[str]] = {}
    for p in spec.get("params") or []:
        if not isinstance(p, Mapping) or not isinstance(p.get("name"), str):
            continue
        pname = p["name"]
        explicit_views = p.get("views")
        if isinstance(explicit_views, list) and explicit_views:
            result[pname] = [str(v) for v in explicit_views if isinstance(v, str)]
        elif param_scope(p) == "view":
            result[pname] = [vid for vid in view_order if pname in view_used_params.get(vid, ())]
    return result


def _validate_query_def(
    qname: str,
    qdef: Any,
    *,
    validator: Callable[[str], Any],
    param_names: set[str],
    param_types: dict[str, str],
    allowed_fields: frozenset[str],
    kind_label: str = "query",
) -> dict[str, Any]:
    if not isinstance(qname, str) or not QUERY_NAME_RE.fullmatch(qname):
        raise PackageError(f"{kind_label.capitalize()} name {qname!r} must be a lowercase slug identifier")
    if not isinstance(qdef, Mapping):
        raise PackageError(f"{kind_label.capitalize()} '{qname}' must be an object with 'sql'")
    extra_q = sorted(set(qdef.keys()) - allowed_fields)
    if extra_q:
        raise PackageError(
            f"Unknown field(s) in {kind_label} '{qname}': {', '.join(extra_q)}; "
            f"allowed: {', '.join(sorted(allowed_fields))}"
        )
    has_kind = "kind" in qdef and qdef["kind"] is not None
    if has_kind:
        qkind = qdef["kind"]
        if not isinstance(qkind, str) or qkind not in DATASET_KINDS:
            raise PackageError(
                f"{kind_label.capitalize()} '{qname}' kind must be one of: {', '.join(sorted(DATASET_KINDS))}"
            )
    raw_sql = qdef.get("sql")
    if not isinstance(raw_sql, str) or not raw_sql.strip():
        raise PackageError(f"{kind_label.capitalize()} '{qname}' must provide a non-empty SQL string")
    try:
        validated_q = validator(raw_sql)
    except Exception as exc:
        raise PackageError(f"{kind_label.capitalize()} '{qname}' failed SQL validation: {exc}") from None

    raw_defaults = qdef.get("defaults", {})
    if raw_defaults is None:
        raw_defaults = {}
    if not isinstance(raw_defaults, Mapping):
        raise PackageError(f"{kind_label.capitalize()} '{qname}' defaults must be an object")

    sql_params = set(validated_q.parameters)
    cleaned_defaults: dict[str, Any] = {}
    for dk, dv in raw_defaults.items():
        if not isinstance(dk, str) or not PARAM_NAME_RE.fullmatch(dk):
            raise PackageError(f"{kind_label.capitalize()} '{qname}' default name {dk!r} is not a valid identifier")
        if dk not in sql_params:
            raise PackageError(f"{kind_label.capitalize()} '{qname}' default '{dk}' is not referenced in its SQL")
        if dk in param_types:
            cleaned_defaults[dk] = validate_param_value(dk, param_types[dk], dv)
        else:
            cleaned_defaults[dk] = _validate_default_literal(qname, dk, dv)

    missing_bindings = sorted(sql_params - param_names - set(cleaned_defaults.keys()))
    if missing_bindings:
        raise PackageError(
            f"{kind_label.capitalize()} '{qname}' references undeclared parameter(s): {', '.join(missing_bindings)}"
        )

    out: dict[str, Any] = {
        "sql": raw_sql.strip(),
        "defaults": cleaned_defaults,
    }
    if has_kind:
        out["kind"] = qdef["kind"]
    return out


def _validate_local_controls(raw: Any, *, view_id: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise PackageError(f"View '{view_id}' local_controls must be a list")
    if len(raw) > MAX_LOCAL_CONTROLS:
        raise PackageError(
            f"View '{view_id}' supports at most {MAX_LOCAL_CONTROLS} local_controls"
        )
    controls: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, ctrl in enumerate(raw):
        if not isinstance(ctrl, Mapping):
            raise PackageError(f"View '{view_id}' local_controls[{idx}] must be an object")
        extra_c = sorted(set(ctrl.keys()) - LOCAL_CONTROL_FIELD_SET)
        if extra_c:
            raise PackageError(
                f"Unknown field(s) in view '{view_id}' local_controls[{idx}]: {', '.join(extra_c)}; "
                f"allowed: {', '.join(sorted(LOCAL_CONTROL_FIELD_SET))}"
            )
        cid = ctrl.get("id")
        if not isinstance(cid, str) or not VIEW_ID_RE.fullmatch(cid):
            raise PackageError(f"View '{view_id}' local_controls[{idx}].id must be a lowercase slug identifier")
        if cid in seen_ids:
            raise PackageError(f"Duplicate local_control id '{cid}' in view '{view_id}'")
        seen_ids.add(cid)

        ctype = ctrl.get("type")
        if not isinstance(ctype, str) or ctype not in LOCAL_CONTROL_TYPES:
            raise PackageError(
                f"View '{view_id}' local_control '{cid}' type must be one of: {', '.join(sorted(LOCAL_CONTROL_TYPES))}"
            )
        clabel = _clean_text(ctrl.get("label"), field=f"local_controls[{idx}].label", max_len=MAX_LABEL_CHARS)
        raw_opts = ctrl.get("options")
        if not isinstance(raw_opts, list) or not raw_opts:
            raise PackageError(f"View '{view_id}' local_control '{cid}' requires a non-empty options list")

        options: list[dict[str, Any]] = []
        opt_values: list[str] = []
        for oidx, opt in enumerate(raw_opts):
            if not isinstance(opt, Mapping):
                raise PackageError(f"View '{view_id}' local_control '{cid}' options[{oidx}] must be an object")
            extra_o = sorted(set(opt.keys()) - LOCAL_CONTROL_OPTION_FIELD_SET)
            if extra_o:
                raise PackageError(
                    f"Unknown field(s) in local_control '{cid}' options[{oidx}]: {', '.join(extra_o)}; "
                    f"allowed: {', '.join(sorted(LOCAL_CONTROL_OPTION_FIELD_SET))}"
                )
            oval = opt.get("value")
            if not isinstance(oval, str) or not oval.strip() or _has_disallowed_control(oval):
                raise PackageError(f"View '{view_id}' local_control '{cid}' options[{oidx}].value must be a clean non-empty string")
            oval = oval.strip()
            olabel = _clean_text(opt.get("label"), field=f"options[{oidx}].label", max_len=MAX_LABEL_CHARS)
            opt_entry: dict[str, Any] = {"value": oval, "label": olabel}
            if opt.get("format") is not None:
                ofmt = opt["format"]
                if not isinstance(ofmt, str) or ofmt not in KPI_FORMATS:
                    raise PackageError(
                        f"View '{view_id}' local_control '{cid}' options[{oidx}].format {ofmt!r} is invalid; "
                        f"allowed: {', '.join(sorted(KPI_FORMATS))}"
                    )
                opt_entry["format"] = ofmt
            options.append(opt_entry)
            opt_values.append(oval)

        raw_default = ctrl.get("default")
        if not isinstance(raw_default, str) or raw_default.strip() not in opt_values:
            raise PackageError(
                f"View '{view_id}' local_control '{cid}' default must match one of its option values"
            )
        default_val = raw_default.strip()

        entry: dict[str, Any] = {
            "id": cid,
            "type": ctype,
            "label": clabel,
            "default": default_val,
            "options": options,
        }
        if ctrl.get("field") is not None:
            entry["field"] = _clean_text(ctrl["field"], field=f"local_controls[{idx}].field", max_len=MAX_LABEL_CHARS)
        controls.append(entry)
    return controls


def _require_non_empty_str(
    blk: Mapping[str, Any],
    key: str,
    *,
    view_id: str,
    block_id: str,
    out: dict[str, Any] | None = None,
) -> str:
    val = blk.get(key)
    if not isinstance(val, str) or not val.strip() or _has_disallowed_control(val):
        raise PackageError(f"View '{view_id}' block '{block_id}' requires a non-empty '{key}' string")
    clean = val.strip()
    if out is not None:
        out[key] = clean
    return clean


def _validate_control_ref(
    val: str,
    *,
    view_id: str,
    block_id: str,
    field_name: str,
    control_ids: set[str],
) -> None:
    if val.startswith("$control."):
        cid = val.removeprefix("$control.")
        if not cid or cid not in control_ids:
            raise PackageError(
                f"View '{view_id}' block '{block_id}' {field_name} references undeclared local control '{cid}'"
            )


_INT_STR_RE = re.compile(r"^[+-]?\d+\Z", re.ASCII)
_COERCE_INT_FIELDS: frozenset[str] = frozenset({
    "span",
    "limit",
    "top_n",
    "decimals",
    "height",
    "page_size",
    "bins",
    "min_sample",
})
_COERCE_BOOL_FIELDS: frozenset[str] = frozenset({
    "show_values",
    "stacked",
    "stack",
    "collapsible",
    "search",
    "show_medians",
})
_ORIENTATION_ALIASES: dict[str, str] = {
    "h": "horizontal",
    "horiz": "horizontal",
    "horizontal": "horizontal",
    "v": "vertical",
    "vert": "vertical",
    "vertical": "vertical",
}


def _coerce_int_str(value: Any) -> Any:
    if isinstance(value, str):
        s = value.strip()
        if _INT_STR_RE.fullmatch(s):
            return int(s)
    return value


def _coerce_bool_str(value: Any) -> Any:
    if isinstance(value, str):
        low = value.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
    return value


def _coerce_block_input(raw_blk: Mapping[str, Any]) -> dict[str, Any]:
    """Apply safe, tolerant schema coercions before strict block validation."""
    blk = dict(raw_blk)
    bkind = blk.get("kind")
    if not isinstance(bkind, str) or bkind not in BLOCK_KINDS:
        return blk

    for key in _COERCE_INT_FIELDS:
        if key in blk and blk[key] is not None:
            blk[key] = _coerce_int_str(blk[key])

    for key in _COERCE_BOOL_FIELDS:
        if key in blk and blk[key] is not None:
            blk[key] = _coerce_bool_str(blk[key])

    if bkind in {"bar", "table"} and "top_n" in blk:
        top_val = blk.pop("top_n")
        if "limit" not in blk or blk["limit"] is None:
            if top_val is not None:
                blk["limit"] = top_val

    if bkind == "bar" and "stacked" in blk:
        stacked_val = blk.pop("stacked")
        if "stack" not in blk or blk["stack"] is None:
            if stacked_val is not None:
                blk["stack"] = stacked_val

    if bkind == "bar" and isinstance(blk.get("orientation"), str):
        ori_norm = _ORIENTATION_ALIASES.get(blk["orientation"].strip().lower())
        if ori_norm is not None:
            blk["orientation"] = ori_norm

    if "value_format" in blk:
        vf = blk.pop("value_format")
        if vf is not None:
            allowed_k = BLOCK_KIND_FIELDS[bkind]
            if isinstance(vf, str) and vf in KPI_FORMATS and "format" in allowed_k and blk.get("format") is None:
                blk["format"] = vf
            elif isinstance(vf, str) and vf in NUMBER_FORMATS and "number_format" in allowed_k and blk.get("number_format") is None:
                blk["number_format"] = vf
            elif "format" in allowed_k and blk.get("format") is None:
                blk["format"] = vf
            elif "number_format" in allowed_k and blk.get("number_format") is None:
                blk["number_format"] = vf

    if "palette" in blk:
        pal = blk.get("palette")
        if pal is None:
            blk.pop("palette", None)
        elif bkind in {"geo_map", "heatmap"} and isinstance(pal, str) and pal in COLOR_SCALE_VALUES and blk.get("color_scale") is None:
            blk["color_scale"] = blk.pop("palette")
        elif bkind in COLOR_MAP_BLOCK_KINDS and isinstance(pal, Mapping) and blk.get("color_map") is None:
            blk["color_map"] = blk.pop("palette")

    return blk


def _validate_block(
    blk: Any,
    *,
    idx: int,
    view_id: str,
    seen_ids: set[str],
    view_datasets: Mapping[str, Any],
    package_queries: Mapping[str, Any],
    control_ids: set[str],
    control_options: Mapping[str, set[str]] | None = None,
    engine_output_ids: frozenset[str] = frozenset(),
    base_dataset_ids: frozenset[str] = frozenset(),
    available_starter_metrics: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], set[str]]:
    if not isinstance(blk, Mapping):
        raise PackageError(f"View '{view_id}' blocks[{idx}] must be an object")

    blk = _coerce_block_input(blk)

    bid = blk.get("id")
    if not isinstance(bid, str) or not VIEW_ID_RE.fullmatch(bid):
        raise PackageError(f"View '{view_id}' blocks[{idx}].id must be a lowercase slug identifier")
    if bid in seen_ids:
        raise PackageError(f"Duplicate block id '{bid}' in view '{view_id}'")
    seen_ids.add(bid)

    bkind = blk.get("kind")
    if not isinstance(bkind, str) or bkind not in BLOCK_KINDS:
        raise PackageError(
            f"View '{view_id}' block '{bid}' has unsupported kind {bkind!r}; allowed: {', '.join(sorted(BLOCK_KINDS))}"
        )

    if bkind == "editorial_html" and "js" in blk:
        raw_js = blk.get("js")
        if raw_js is not None and (not isinstance(raw_js, str) or raw_js.strip()):
            raise PackageError(
                f"View '{view_id}' editorial_html block '{bid}' cannot contain JavaScript; "
                "use <fo-viz>, <fo-val>, and <fo-table> tags or use kind='custom_sandbox'."
            )
        blk = {k: v for k, v in blk.items() if k != "js"}

    allowed_fields = COMMON_BLOCK_FIELDS | BLOCK_KIND_FIELDS[bkind]
    extra_b = sorted(set(blk.keys()) - allowed_fields)
    if extra_b:
        raise PackageError(
            f"Unknown field(s) in view '{view_id}' block '{bid}' (kind={bkind!r}): {', '.join(extra_b)}; "
            f"allowed for {bkind}: {', '.join(sorted(BLOCK_KIND_FIELDS[bkind]))} "
            f"(common: {', '.join(sorted(COMMON_BLOCK_FIELDS))}). "
            "For bespoke UI interactions not covered by Tier-1 fields, convert only this block to "
            "kind='custom_sandbox' (reusing window.forkops.viz.*, filter_by, and window.forkops.setCrossFilter) "
            "instead of asking the user about ForkOps internals."
        )

    out = deepcopy(dict(blk))
    referenced_pkg_queries: set[str] = set()

    if "span" in blk and blk["span"] is not None:
        span = blk["span"]
        if isinstance(span, bool) or not isinstance(span, int) or not (1 <= span <= 12):
            raise PackageError(f"View '{view_id}' block '{bid}' span must be an integer between 1 and 12")
    if "title" in blk and blk["title"] is not None:
        out["title"] = _clean_text(blk["title"], field=f"block '{bid}' title", max_len=MAX_TITLE_CHARS)
    if "subtitle" in blk and blk["subtitle"] is not None:
        out["subtitle"] = _clean_text(blk["subtitle"], field=f"block '{bid}' subtitle", max_len=MAX_SUMMARY_CHARS)
    if "min_sample" in blk and blk["min_sample"] is not None:
        ms = blk["min_sample"]
        if isinstance(ms, bool) or not isinstance(ms, int) or ms < 1:
            raise PackageError(f"View '{view_id}' block '{bid}' min_sample must be a positive integer")
    if "collapsible" in blk and blk["collapsible"] is not None:
        if not isinstance(blk["collapsible"], bool):
            raise PackageError(f"View '{view_id}' block '{bid}' collapsible must be a boolean")
        out["collapsible"] = blk["collapsible"]
    if "default_collapsed" in blk and blk["default_collapsed"] is not None:
        if not isinstance(blk["default_collapsed"], bool):
            raise PackageError(f"View '{view_id}' block '{bid}' default_collapsed must be a boolean")
        out["default_collapsed"] = blk["default_collapsed"]
    if blk.get("collapsible") is False and blk.get("default_collapsed") is True:
        raise PackageError(
            f"View '{view_id}' block '{bid}' cannot set default_collapsed=true when collapsible=false"
        )
    if "hidden" in blk:
        raw_hidden = blk["hidden"]
        if raw_hidden is None or raw_hidden is False:
            out.pop("hidden", None)
        elif raw_hidden is True:
            out["hidden"] = True
        else:
            raise PackageError(f"View '{view_id}' block '{bid}' hidden must be a boolean")
    if "density" in blk:
        raw_density = blk["density"]
        if raw_density is None:
            out.pop("density", None)
        elif not isinstance(raw_density, str) or raw_density not in BLOCK_DENSITIES:
            raise PackageError(
                f"View '{view_id}' block '{bid}' density {raw_density!r} is invalid; "
                f"allowed: {', '.join(sorted(BLOCK_DENSITIES))}"
            )
        else:
            out["density"] = raw_density
    if "deal_ids_col" in blk and blk["deal_ids_col"] is not None:
        out["deal_ids_col"] = _require_non_empty_str(blk, "deal_ids_col", view_id=view_id, block_id=bid)
        _validate_control_ref(
            out["deal_ids_col"],
            view_id=view_id,
            block_id=bid,
            field_name="deal_ids_col",
            control_ids=control_ids,
        )
    if "filter_by" in blk and blk["filter_by"] is not None:
        fby = blk["filter_by"]
        if not isinstance(fby, list) or not all(
            isinstance(x, str) and x.strip() and not _has_disallowed_control(x) for x in fby
        ):
            raise PackageError(f"View '{view_id}' block '{bid}' filter_by must be a list of column names")
        clean_fby: list[str] = []
        for fidx, fcol in enumerate(fby):
            fcol_clean = fcol.strip()
            _validate_control_ref(
                fcol_clean,
                view_id=view_id,
                block_id=bid,
                field_name=f"filter_by[{fidx}]",
                control_ids=control_ids,
            )
            clean_fby.append(fcol_clean)
        out["filter_by"] = clean_fby
    if "cross_filter" in blk and blk["cross_filter"] is not None:
        cf = blk["cross_filter"]
        if not isinstance(cf, Mapping) or set(cf.keys()) != {"field"} or not isinstance(cf.get("field"), str) or not cf["field"].strip():
            raise PackageError(f"View '{view_id}' block '{bid}' cross_filter must be an object with a non-empty 'field'")
        cf_field = cf["field"].strip()
        if _has_disallowed_control(cf_field):
            raise PackageError(f"View '{view_id}' block '{bid}' cross_filter.field contains disallowed control characters")
        _validate_control_ref(
            cf_field,
            view_id=view_id,
            block_id=bid,
            field_name="cross_filter.field",
            control_ids=control_ids,
        )
        out["cross_filter"] = {"field": cf_field}

    ds_name = blk.get("dataset")
    if bkind == "native_story":
        if ds_name is not None:
            raise PackageError(f"View '{view_id}' native_story block '{bid}' cannot bind a dataset")
        for flag_k in ("show_signals", "show_recommendations", "show_assumptions", "show_calibration"):
            if flag_k in blk and blk[flag_k] is not None:
                if not isinstance(blk[flag_k], bool):
                    raise PackageError(f"View '{view_id}' native_story block '{bid}' {flag_k} must be a boolean")
                out[flag_k] = blk[flag_k]
        return out, referenced_pkg_queries

    if bkind == "native_kpi_strip":
        if ds_name is not None:
            raise PackageError(f"View '{view_id}' native_kpi_strip block '{bid}' cannot bind a dataset")
        for list_k in ("kpis", "hidden_kpis"):
            if list_k in blk and blk[list_k] is not None:
                raw_ids = blk[list_k]
                if not isinstance(raw_ids, list):
                    raise PackageError(f"View '{view_id}' native_kpi_strip block '{bid}' {list_k} must be a list")
                cleaned_ids: list[str] = []
                for kid in raw_ids:
                    if not isinstance(kid, str) or kid not in BASE_KPI_ID_SET:
                        raise PackageError(
                            f"View '{view_id}' native_kpi_strip block '{bid}' has unknown KPI {kid!r} in {list_k}; "
                            f"allowed: {', '.join(BASE_KPI_IDS)}"
                        )
                    if kid not in cleaned_ids:
                        cleaned_ids.append(kid)
                out[list_k] = cleaned_ids
        return out, referenced_pkg_queries

    if bkind == "native_card":
        if ds_name is not None:
            raise PackageError(f"View '{view_id}' native_card block '{bid}' cannot bind a dataset")
        card = blk.get("card")
        metric = blk.get("metric")
        if card is None and metric is None:
            raise PackageError(f"View '{view_id}' native_card block '{bid}' requires 'card' or 'metric'")
        if card is not None:
            if not isinstance(card, str) or card not in NATIVE_CARDS:
                raise PackageError(
                    f"View '{view_id}' native_card block '{bid}' has unknown card {card!r}; allowed: {', '.join(sorted(NATIVE_CARDS))}"
                )
        if metric is not None:
            if not isinstance(metric, str) or metric not in STARTER_METRIC_SET:
                raise PackageError(
                    f"View '{view_id}' native_card block '{bid}' has unknown metric {metric!r}; allowed: {', '.join(STARTER_METRICS)}"
                )
            if card is not None and card != f"sales_analytics:{metric}":
                raise PackageError(
                    f"View '{view_id}' native_card block '{bid}' card '{card}' conflicts with metric '{metric}'"
                )
        if "display" in blk:
            disp = blk["display"]
            if disp is None:
                out.pop("display", None)
            elif not isinstance(disp, str) or disp not in NATIVE_CARD_DISPLAYS:
                raise PackageError(
                    f"View '{view_id}' native_card block '{bid}' display {disp!r} is invalid; "
                    f"allowed: {', '.join(sorted(NATIVE_CARD_DISPLAYS))}"
                )
            else:
                out["display"] = disp
        if "layout" in blk:
            raw_lay = blk["layout"]
            if raw_lay is None:
                out.pop("layout", None)
            elif isinstance(raw_lay, str):
                lay = _NATIVE_LAYOUT_ALIASES.get(raw_lay.strip().lower().replace(" ", "_"), raw_lay.strip().lower())
                if lay not in NATIVE_CARD_LAYOUTS:
                    raise PackageError(
                        f"View '{view_id}' native_card block '{bid}' layout {raw_lay!r} is invalid; "
                        f"allowed: {', '.join(sorted(NATIVE_CARD_LAYOUTS))}"
                    )
                out["layout"] = lay
            else:
                raise PackageError(
                    f"View '{view_id}' native_card block '{bid}' layout {raw_lay!r} is invalid; "
                    f"allowed: {', '.join(sorted(NATIVE_CARD_LAYOUTS))}"
                )
        return out, referenced_pkg_queries

    if ds_name is not None:
        if not isinstance(ds_name, str) or not ds_name.strip():
            raise PackageError(f"View '{view_id}' block '{bid}' dataset must be a non-empty string")
        ds_clean = ds_name.strip()
        if (
            ds_clean not in view_datasets
            and ds_clean not in package_queries
            and ds_clean not in engine_output_ids
            and ds_clean not in base_dataset_ids
        ):
            if ds_clean in BASE_DATASET_IDS:
                metric_nm = ds_clean.split(":", 1)[1]
                raise PackageError(
                    f"View '{view_id}' block '{bid}' references built-in dataset '{ds_clean}', "
                    f"which requires extends='sales_analytics@v1' or '{metric_nm}' in starter_metrics"
                )
            raise PackageError(
                f"View '{view_id}' block '{bid}' references undeclared dataset '{ds_clean}'"
            )
        if ds_clean not in view_datasets and ds_clean in package_queries:
            referenced_pkg_queries.add(ds_clean)
        out["dataset"] = ds_clean

    def _require_dataset() -> str:
        if "dataset" not in out or not out["dataset"]:
            raise PackageError(f"View '{view_id}' {bkind} block '{bid}' requires a 'dataset'")
        return str(out["dataset"])

    if bkind in FORMATTABLE_BLOCK_KINDS and blk.get("format") is not None:
        fmt = blk["format"]
        if not isinstance(fmt, str) or fmt not in KPI_FORMATS:
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' has invalid format {fmt!r}; "
                f"allowed: {', '.join(sorted(KPI_FORMATS))}"
            )

    if bkind in DISPLAYABLE_BLOCK_KINDS and "display" in blk:
        disp = blk["display"]
        if disp is None:
            out.pop("display", None)
        elif not isinstance(disp, str) or disp not in BLOCK_DISPLAYS:
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' display {disp!r} is invalid; "
                f"allowed: {', '.join(sorted(BLOCK_DISPLAYS))}"
            )
        else:
            out["display"] = disp

    if bkind in SORTABLE_CHART_KINDS and "sort" in blk:
        csort = blk["sort"]
        if csort is None:
            out.pop("sort", None)
        elif not isinstance(csort, str) or csort not in CHART_SORTS:
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' sort {csort!r} is invalid; "
                f"allowed: {', '.join(sorted(CHART_SORTS))}"
            )
        else:
            out["sort"] = csort

    if bkind in SHOW_VALUES_BLOCK_KINDS and "show_values" in blk:
        sv = blk["show_values"]
        if sv is None:
            out.pop("show_values", None)
        elif not isinstance(sv, bool):
            raise PackageError(f"View '{view_id}' {bkind} '{bid}' show_values must be a boolean")
        else:
            out["show_values"] = sv

    if bkind in NUMBER_FORMAT_BLOCK_KINDS and "number_format" in blk:
        nf = blk["number_format"]
        if nf is None:
            out.pop("number_format", None)
        elif not isinstance(nf, str) or nf not in NUMBER_FORMATS:
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' number_format {nf!r} is invalid; "
                f"allowed: {', '.join(sorted(NUMBER_FORMATS))}"
            )
        else:
            out["number_format"] = nf

    if bkind in DECIMALS_BLOCK_KINDS and "decimals" in blk:
        dec_val = blk["decimals"]
        if dec_val is None:
            out.pop("decimals", None)
        elif isinstance(dec_val, bool) or not isinstance(dec_val, int) or not (0 <= dec_val <= 4):
            raise PackageError(f"View '{view_id}' {bkind} '{bid}' decimals must be an integer between 0 and 4")
        else:
            out["decimals"] = dec_val

    if bkind in PALETTE_BLOCK_KINDS and "palette" in blk:
        pal_val = blk["palette"]
        if pal_val is None:
            out.pop("palette", None)
        elif not isinstance(pal_val, str) or not pal_val.strip() or len(pal_val.strip()) > 32 or _has_disallowed_control(pal_val):
            raise PackageError(f"View '{view_id}' {bkind} '{bid}' palette must be a clean string (1-32 chars)")
        else:
            out["palette"] = pal_val.strip()

    if bkind in VARIANT_BLOCK_KINDS and "variant" in blk:
        var = blk["variant"]
        if var is None:
            out.pop("variant", None)
        elif not isinstance(var, str) or var not in BLOCK_VARIANTS:
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' variant {var!r} is invalid; "
                f"allowed: {', '.join(sorted(BLOCK_VARIANTS))}"
            )
        else:
            out["variant"] = var

    if bkind in TOOLTIP_COLS_BLOCK_KINDS and blk.get("tooltip_cols") is not None:
        tcols = blk["tooltip_cols"]
        if (
            not isinstance(tcols, list)
            or len(tcols) > 12
            or not all(isinstance(c, str) and c.strip() and not _has_disallowed_control(c) for c in tcols)
        ):
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' tooltip_cols must be a list of up to 12 column names"
            )
        clean_tcols: list[str] = []
        for tidx, tcol in enumerate(tcols):
            tcol_clean = tcol.strip()
            _validate_control_ref(
                tcol_clean,
                view_id=view_id,
                block_id=bid,
                field_name=f"tooltip_cols[{tidx}]",
                control_ids=control_ids,
            )
            clean_tcols.append(tcol_clean)
        out["tooltip_cols"] = clean_tcols

    if bkind in COLOR_MAP_BLOCK_KINDS and blk.get("color_map") is not None:
        raw_cm = blk["color_map"]
        if not isinstance(raw_cm, Mapping) or len(raw_cm) > 32:
            raise PackageError(
                f"View '{view_id}' {bkind} '{bid}' color_map must be an object with up to 32 entries"
            )
        clean_cm: dict[str, str] = {}
        for ck, cv in raw_cm.items():
            if not isinstance(ck, str) or not ck.strip() or len(ck.strip()) > 80 or _has_disallowed_control(ck):
                raise PackageError(
                    f"View '{view_id}' {bkind} '{bid}' color_map keys must be non-empty strings (<= 80 chars)"
                )
            if not isinstance(cv, str) or not cv.strip():
                raise PackageError(
                    f"View '{view_id}' {bkind} '{bid}' color_map[{ck!r}] must be a semantic tone or #RRGGBB hex color"
                )
            cv_norm = cv.strip().lower()
            if cv_norm not in COLOR_MAP_TOKENS and not _COLOR_HEX_RE.fullmatch(cv_norm):
                raise PackageError(
                    f"View '{view_id}' {bkind} '{bid}' color_map[{ck!r}] has invalid color {cv!r}; "
                    f"allowed tokens: {', '.join(sorted(COLOR_MAP_TOKENS))} or #RRGGBB hex"
                )
            clean_cm[ck.strip()] = cv_norm
        out["color_map"] = clean_cm

    if bkind in AXIS_LABEL_BLOCK_KINDS:
        for ax_key in ("x_label", "y_label"):
            if blk.get(ax_key) is not None:
                out[ax_key] = _clean_text(blk[ax_key], field=f"{bkind} '{bid}' {ax_key}", max_len=MAX_LABEL_CHARS)

    if bkind == "kpi_strip":
        items = blk.get("items")
        if items is None:
            _require_dataset()
        else:
            if not isinstance(items, list) or not (1 <= len(items) <= 8):
                raise PackageError(f"View '{view_id}' kpi_strip block '{bid}' items must contain 1 to 8 items")
            for iidx, item in enumerate(items):
                if not isinstance(item, Mapping):
                    raise PackageError(f"View '{view_id}' kpi_strip '{bid}' items[{iidx}] must be an object")
                extra_i = sorted(set(item.keys()) - KPI_ITEM_FIELD_SET)
                if extra_i:
                    raise PackageError(
                        f"Unknown field(s) in kpi_strip '{bid}' items[{iidx}]: {', '.join(extra_i)}; "
                        f"allowed: {', '.join(sorted(KPI_ITEM_FIELD_SET))}"
                    )
                _clean_text(item.get("label"), field=f"items[{iidx}].label", max_len=MAX_LABEL_CHARS)
                has_field = isinstance(item.get("field"), str) and bool(item["field"].strip())
                has_value = "value" in item and item["value"] is not None
                if not has_field and not has_value:
                    raise PackageError(
                        f"View '{view_id}' kpi_strip '{bid}' items[{iidx}] requires 'field' or 'value'"
                    )
                if has_field:
                    _require_dataset()
                    if _has_disallowed_control(item["field"]):
                        raise PackageError(
                            f"View '{view_id}' kpi_strip '{bid}' items[{iidx}].field contains disallowed control characters"
                        )
                    field_clean = item["field"].strip()
                    _validate_control_ref(
                        field_clean, view_id=view_id, block_id=bid, field_name=f"items[{iidx}].field", control_ids=control_ids
                    )
                    out["items"][iidx]["field"] = field_clean
                if item.get("deal_ids_col") is not None:
                    dcol = _require_non_empty_str(
                        item, "deal_ids_col", view_id=view_id, block_id=bid, out=out["items"][iidx]
                    )
                    _require_dataset()
                    _validate_control_ref(
                        dcol,
                        view_id=view_id,
                        block_id=bid,
                        field_name=f"items[{iidx}].deal_ids_col",
                        control_ids=control_ids,
                    )
                if item.get("format") is not None:
                    if not isinstance(item["format"], str) or item["format"] not in KPI_FORMATS:
                        raise PackageError(
                            f"View '{view_id}' kpi_strip '{bid}' items[{iidx}] has invalid format {item['format']!r}; "
                            f"allowed: {', '.join(sorted(KPI_FORMATS))}"
                        )
                if item.get("tone") is not None:
                    if not isinstance(item["tone"], str) or item["tone"] not in TONE_VALUES:
                        raise PackageError(
                            f"View '{view_id}' kpi_strip '{bid}' items[{iidx}] has invalid tone {item['tone']!r}; "
                            f"allowed: {', '.join(sorted(TONE_VALUES))}"
                        )
                if "hidden" in item:
                    raw_ih = item["hidden"]
                    if raw_ih is None or raw_ih is False:
                        out["items"][iidx].pop("hidden", None)
                    elif raw_ih is True:
                        out["items"][iidx]["hidden"] = True
                    else:
                        raise PackageError(
                            f"View '{view_id}' kpi_strip '{bid}' items[{iidx}] hidden must be a boolean"
                        )

    elif bkind == "geo_map":
        _require_dataset()
        map_id = _require_non_empty_str(blk, "map", view_id=view_id, block_id=bid, out=out)
        if not VIEW_ID_RE.fullmatch(map_id) and not QUERY_NAME_RE.fullmatch(map_id):
            raise PackageError(
                f"View '{view_id}' geo_map '{bid}' map must be a valid map identifier; "
                f"canonical: {', '.join(GEO_MAP_IDS)}"
            )
        reg_col = _require_non_empty_str(blk, "region_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(reg_col, view_id=view_id, block_id=bid, field_name="region_col", control_ids=control_ids)
        val_col = _require_non_empty_str(blk, "value_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(val_col, view_id=view_id, block_id=bid, field_name="value_col", control_ids=control_ids)
        for geo_layout_key in ("mode", "layout"):
            if blk.get(geo_layout_key) is not None:
                glv = blk[geo_layout_key]
                if not isinstance(glv, str) or glv not in GEO_MAP_LAYOUTS:
                    raise PackageError(
                        f"View '{view_id}' geo_map '{bid}' {geo_layout_key} {glv!r} is invalid; "
                        f"allowed: {', '.join(sorted(GEO_MAP_LAYOUTS))}"
                    )
        if blk.get("color_scale") is not None:
            cs = blk["color_scale"]
            if not isinstance(cs, str) or cs not in COLOR_SCALE_VALUES:
                raise PackageError(
                    f"View '{view_id}' geo_map '{bid}' color_scale {cs!r} is invalid; "
                    f"allowed: {', '.join(sorted(COLOR_SCALE_VALUES))}"
                )

    elif bkind == "funnel":
        _require_dataset()
        st_col = _require_non_empty_str(blk, "stage_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(st_col, view_id=view_id, block_id=bid, field_name="stage_col", control_ids=control_ids)
        val_col = _require_non_empty_str(blk, "value_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(val_col, view_id=view_id, block_id=bid, field_name="value_col", control_ids=control_ids)
        for opt_field in ("order_col", "count_col", "days_col"):
            if blk.get(opt_field) is not None:
                opt_val = _require_non_empty_str(blk, opt_field, view_id=view_id, block_id=bid, out=out)
                _validate_control_ref(
                    opt_val, view_id=view_id, block_id=bid, field_name=opt_field, control_ids=control_ids
                )

    elif bkind == "bar":
        _require_dataset()
        x_col = _require_non_empty_str(blk, "x", view_id=view_id, block_id=bid, out=out)
        y_col = _require_non_empty_str(blk, "y", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(x_col, view_id=view_id, block_id=bid, field_name="x", control_ids=control_ids)
        _validate_control_ref(y_col, view_id=view_id, block_id=bid, field_name="y", control_ids=control_ids)
        if blk.get("series") is not None:
            ser_col = _require_non_empty_str(blk, "series", view_id=view_id, block_id=bid, out=out)
            _validate_control_ref(ser_col, view_id=view_id, block_id=bid, field_name="series", control_ids=control_ids)
        if blk.get("orientation") is not None and blk["orientation"] not in BAR_ORIENTATIONS:
            raise PackageError(
                f"View '{view_id}' bar '{bid}' orientation must be one of: {', '.join(sorted(BAR_ORIENTATIONS))}"
            )
        raw_stack = blk.get("stack")
        if raw_stack is not None and not isinstance(raw_stack, bool) and raw_stack not in BAR_STACK_STRINGS:
            raise PackageError(
                f"View '{view_id}' bar '{bid}' stack must be a boolean or one of: {', '.join(sorted(BAR_STACK_STRINGS))}"
            )
        if blk.get("limit") is not None:
            lim = blk["limit"]
            if isinstance(lim, bool) or not isinstance(lim, int) or lim < 1:
                raise PackageError(f"View '{view_id}' bar '{bid}' limit must be a positive integer")
        if blk.get("target") is not None:
            tgt = blk["target"]
            if isinstance(tgt, bool) or not isinstance(tgt, (int, float)) or not math.isfinite(tgt):
                raise PackageError(f"View '{view_id}' bar '{bid}' target must be a finite number")
        if blk.get("target_col") is not None:
            tcol = _require_non_empty_str(blk, "target_col", view_id=view_id, block_id=bid, out=out)
            _validate_control_ref(tcol, view_id=view_id, block_id=bid, field_name="target_col", control_ids=control_ids)

    elif bkind in {"line", "area"}:
        _require_dataset()
        x_col = _require_non_empty_str(blk, "x", view_id=view_id, block_id=bid, out=out)
        y_col = _require_non_empty_str(blk, "y", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(x_col, view_id=view_id, block_id=bid, field_name="x", control_ids=control_ids)
        _validate_control_ref(y_col, view_id=view_id, block_id=bid, field_name="y", control_ids=control_ids)
        for opt_field in ("series", "benchmark_col"):
            if blk.get(opt_field) is not None:
                opt_val = _require_non_empty_str(blk, opt_field, view_id=view_id, block_id=bid, out=out)
                _validate_control_ref(
                    opt_val, view_id=view_id, block_id=bid, field_name=opt_field, control_ids=control_ids
                )
        if blk.get("reference_line") is not None:
            rl = blk["reference_line"]
            if not isinstance(rl, Mapping):
                raise PackageError(
                    f"View '{view_id}' {bkind} '{bid}' reference_line must be an object with 'value' and optional 'label'"
                )
            extra_rl = sorted(set(rl.keys()) - REFERENCE_LINE_FIELD_SET)
            if extra_rl:
                raise PackageError(
                    f"Unknown field(s) in {bkind} '{bid}' reference_line: {', '.join(extra_rl)}; "
                    f"allowed: {', '.join(sorted(REFERENCE_LINE_FIELD_SET))}"
                )
            rl_val = rl.get("value")
            if isinstance(rl_val, bool) or not isinstance(rl_val, (int, float)) or not math.isfinite(rl_val):
                raise PackageError(
                    f"View '{view_id}' {bkind} '{bid}' reference_line.value must be a finite number"
                )
            clean_rl: dict[str, Any] = {"value": rl_val}
            if rl.get("label") is not None:
                clean_rl["label"] = _clean_text(
                    rl["label"],
                    field=f"{bkind} '{bid}' reference_line.label",
                    max_len=MAX_LABEL_CHARS,
                )
            out["reference_line"] = clean_rl

    elif bkind == "waterfall":
        _require_dataset()
        if not blk.get("category_col") and not blk.get("step_col"):
            raise PackageError(f"View '{view_id}' waterfall '{bid}' requires 'category_col' or 'step_col'")
        if blk.get("category_col") is not None:
            cat_col = _require_non_empty_str(blk, "category_col", view_id=view_id, block_id=bid, out=out)
            _validate_control_ref(
                cat_col, view_id=view_id, block_id=bid, field_name="category_col", control_ids=control_ids
            )
        if blk.get("step_col") is not None:
            step_col = _require_non_empty_str(blk, "step_col", view_id=view_id, block_id=bid, out=out)
            _validate_control_ref(
                step_col, view_id=view_id, block_id=bid, field_name="step_col", control_ids=control_ids
            )
        val_col = _require_non_empty_str(blk, "value_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(val_col, view_id=view_id, block_id=bid, field_name="value_col", control_ids=control_ids)
        t_col = _require_non_empty_str(blk, "type_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(t_col, view_id=view_id, block_id=bid, field_name="type_col", control_ids=control_ids)

    elif bkind == "heatmap":
        _require_dataset()
        x_col = _require_non_empty_str(blk, "x", view_id=view_id, block_id=bid, out=out)
        y_col = _require_non_empty_str(blk, "y", view_id=view_id, block_id=bid, out=out)
        val_col = _require_non_empty_str(blk, "value_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(x_col, view_id=view_id, block_id=bid, field_name="x", control_ids=control_ids)
        _validate_control_ref(y_col, view_id=view_id, block_id=bid, field_name="y", control_ids=control_ids)
        _validate_control_ref(val_col, view_id=view_id, block_id=bid, field_name="value_col", control_ids=control_ids)
        if blk.get("count_col") is not None:
            cnt_col = _require_non_empty_str(blk, "count_col", view_id=view_id, block_id=bid, out=out)
            _validate_control_ref(
                cnt_col, view_id=view_id, block_id=bid, field_name="count_col", control_ids=control_ids
            )
        if blk.get("color_scale") is not None:
            cs = blk["color_scale"]
            if not isinstance(cs, str) or cs not in COLOR_SCALE_VALUES:
                raise PackageError(
                    f"View '{view_id}' heatmap '{bid}' color_scale {cs!r} is invalid; "
                    f"allowed: {', '.join(sorted(COLOR_SCALE_VALUES))}"
                )

    elif bkind == "scatter":
        _require_dataset()
        x_col = _require_non_empty_str(blk, "x", view_id=view_id, block_id=bid, out=out)
        y_col = _require_non_empty_str(blk, "y", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(x_col, view_id=view_id, block_id=bid, field_name="x", control_ids=control_ids)
        _validate_control_ref(y_col, view_id=view_id, block_id=bid, field_name="y", control_ids=control_ids)
        for opt_field in ("size_col", "color_col", "label_col", "deal_id_col"):
            if blk.get(opt_field) is not None:
                opt_val = _require_non_empty_str(blk, opt_field, view_id=view_id, block_id=bid, out=out)
                _validate_control_ref(
                    opt_val, view_id=view_id, block_id=bid, field_name=opt_field, control_ids=control_ids
                )
        if blk.get("show_medians") is not None and not isinstance(blk["show_medians"], bool):
            raise PackageError(f"View '{view_id}' scatter '{bid}' show_medians must be a boolean")

    elif bkind == "combo":
        _require_dataset()
        x_col = _require_non_empty_str(blk, "x", view_id=view_id, block_id=bid, out=out)
        by_col = _require_non_empty_str(blk, "bar_y", view_id=view_id, block_id=bid, out=out)
        ly_col = _require_non_empty_str(blk, "line_y", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(x_col, view_id=view_id, block_id=bid, field_name="x", control_ids=control_ids)
        _validate_control_ref(by_col, view_id=view_id, block_id=bid, field_name="bar_y", control_ids=control_ids)
        _validate_control_ref(ly_col, view_id=view_id, block_id=bid, field_name="line_y", control_ids=control_ids)
        if blk.get("y2_label") is not None:
            out["y2_label"] = _clean_text(blk["y2_label"], field=f"combo '{bid}' y2_label", max_len=MAX_LABEL_CHARS)

    elif bkind == "distribution":
        _require_dataset()
        val_col = _require_non_empty_str(blk, "value_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(val_col, view_id=view_id, block_id=bid, field_name="value_col", control_ids=control_ids)
        for opt_field in ("group_col", "label_col", "deal_id_col"):
            if blk.get(opt_field) is not None:
                opt_val = _require_non_empty_str(blk, opt_field, view_id=view_id, block_id=bid, out=out)
                _validate_control_ref(
                    opt_val, view_id=view_id, block_id=bid, field_name=opt_field, control_ids=control_ids
                )
        if blk.get("bins") is not None:
            bins_val = blk["bins"]
            if isinstance(bins_val, bool) or not isinstance(bins_val, int) or not (4 <= bins_val <= 30):
                raise PackageError(f"View '{view_id}' distribution '{bid}' bins must be an integer between 4 and 30")
        if blk.get("mode") is not None:
            dmode = blk["mode"]
            if not isinstance(dmode, str) or dmode not in DISTRIBUTION_MODES:
                raise PackageError(
                    f"View '{view_id}' distribution '{bid}' mode {dmode!r} is invalid; "
                    f"allowed: {', '.join(sorted(DISTRIBUTION_MODES))}"
                )

    elif bkind == "dumbbell":
        _require_dataset()
        cat_col = _require_non_empty_str(blk, "category_col", view_id=view_id, block_id=bid, out=out)
        start_col = _require_non_empty_str(blk, "start_col", view_id=view_id, block_id=bid, out=out)
        end_col = _require_non_empty_str(blk, "end_col", view_id=view_id, block_id=bid, out=out)
        _validate_control_ref(cat_col, view_id=view_id, block_id=bid, field_name="category_col", control_ids=control_ids)
        _validate_control_ref(start_col, view_id=view_id, block_id=bid, field_name="start_col", control_ids=control_ids)
        _validate_control_ref(end_col, view_id=view_id, block_id=bid, field_name="end_col", control_ids=control_ids)
        for lbl_key in ("start_label", "end_label"):
            if blk.get(lbl_key) is not None:
                out[lbl_key] = _clean_text(blk[lbl_key], field=f"dumbbell '{bid}' {lbl_key}", max_len=MAX_LABEL_CHARS)
        if "sort" in blk:
            dsort = blk["sort"]
            if dsort is None:
                out.pop("sort", None)
            elif not isinstance(dsort, str) or dsort not in DUMBBELL_SORTS:
                raise PackageError(
                    f"View '{view_id}' dumbbell '{bid}' sort {dsort!r} is invalid; "
                    f"allowed: {', '.join(sorted(DUMBBELL_SORTS))}"
                )
            else:
                out["sort"] = dsort

    elif bkind == "table":
        _require_dataset()
        cols = blk.get("columns")
        if not isinstance(cols, list) or not cols:
            raise PackageError(f"View '{view_id}' table '{bid}' requires a non-empty 'columns' list")
        for cidx, col in enumerate(cols):
            if not isinstance(col, Mapping):
                raise PackageError(f"View '{view_id}' table '{bid}' columns[{cidx}] must be an object")
            extra_col = sorted(set(col.keys()) - TABLE_COLUMN_FIELD_SET)
            if extra_col:
                raise PackageError(
                    f"Unknown field(s) in table '{bid}' columns[{cidx}]: {', '.join(extra_col)}; "
                    f"allowed: {', '.join(sorted(TABLE_COLUMN_FIELD_SET))}"
                )
            if (
                not isinstance(col.get("field"), str)
                or not col["field"].strip()
                or _has_disallowed_control(col["field"])
            ):
                raise PackageError(f"View '{view_id}' table '{bid}' columns[{cidx}].field must be non-empty")
            col_field = col["field"].strip()
            _validate_control_ref(
                col_field,
                view_id=view_id,
                block_id=bid,
                field_name=f"columns[{cidx}].field",
                control_ids=control_ids,
            )
            out["columns"][cidx]["field"] = col_field
            _clean_text(col.get("label"), field=f"columns[{cidx}].label", max_len=MAX_LABEL_CHARS)
            if col.get("format") is not None and col["format"] not in TABLE_FORMATS:
                raise PackageError(
                    f"View '{view_id}' table '{bid}' columns[{cidx}] has invalid format {col['format']!r}; "
                    f"allowed: {', '.join(sorted(TABLE_FORMATS))}"
                )
            if col.get("align") is not None and col["align"] not in TABLE_ALIGN_VALUES:
                raise PackageError(
                    f"View '{view_id}' table '{bid}' columns[{cidx}] align must be one of: "
                    f"{', '.join(sorted(TABLE_ALIGN_VALUES))}"
                )
        if blk.get("search") is not None and not isinstance(blk["search"], bool):
            raise PackageError(f"View '{view_id}' table '{bid}' search must be a boolean")
        if blk.get("page_size") is not None:
            ps = blk["page_size"]
            if isinstance(ps, bool) or not isinstance(ps, int) or ps < 1:
                raise PackageError(f"View '{view_id}' table '{bid}' page_size must be a positive integer")
        if blk.get("limit") is not None:
            tlim = blk["limit"]
            if isinstance(tlim, bool) or not isinstance(tlim, int) or tlim < 1:
                raise PackageError(f"View '{view_id}' table '{bid}' limit must be a positive integer")
        if "sort" in blk:
            tsort = blk["sort"]
            if tsort is None:
                out.pop("sort", None)
            elif isinstance(tsort, str):
                if tsort not in CHART_SORTS:
                    raise PackageError(
                        f"View '{view_id}' table '{bid}' sort {tsort!r} is invalid; "
                        f"allowed: {', '.join(sorted(CHART_SORTS))} or {{\"field\":\"<col>\",\"dir\":\"asc\"|\"desc\"}}"
                    )
                out["sort"] = tsort
            elif isinstance(tsort, Mapping):
                extra_ts = sorted(set(tsort.keys()) - TABLE_SORT_FIELD_SET)
                if extra_ts:
                    raise PackageError(
                        f"Unknown field(s) in table '{bid}' sort: {', '.join(extra_ts)}; "
                        f"allowed: {', '.join(sorted(TABLE_SORT_FIELD_SET))}"
                    )
                sf = tsort.get("field")
                if not isinstance(sf, str) or not sf.strip() or _has_disallowed_control(sf):
                    raise PackageError(f"View '{view_id}' table '{bid}' sort.field must be a non-empty string")
                sf_clean = sf.strip()
                _validate_control_ref(
                    sf_clean,
                    view_id=view_id,
                    block_id=bid,
                    field_name="sort.field",
                    control_ids=control_ids,
                )
                sdir = tsort.get("dir")
                if not isinstance(sdir, str) or sdir not in TABLE_SORT_DIRS:
                    raise PackageError(
                        f"View '{view_id}' table '{bid}' sort.dir {sdir!r} is invalid; "
                        f"allowed: {', '.join(sorted(TABLE_SORT_DIRS))}"
                    )
                out["sort"] = {"field": sf_clean, "dir": sdir}
            else:
                raise PackageError(
                    f"View '{view_id}' table '{bid}' sort must be one of {', '.join(sorted(CHART_SORTS))} "
                    "or an object {\"field\": \"<col>\", \"dir\": \"asc\"|\"desc\"}"
                )
        if blk.get("summary_row") is not None:
            raw_sr = blk["summary_row"]
            if not isinstance(raw_sr, Mapping) or not raw_sr:
                raise PackageError(
                    f"View '{view_id}' table '{bid}' summary_row must be a non-empty object mapping "
                    "column field names to precomputed scalar values (e.g. {\"dealname\": \"Total\", \"amount\": 150})"
                )
            valid_sr_fields: set[str] = set()
            for col_c in out["columns"]:
                cf = col_c["field"]
                if cf.startswith("$control."):
                    cid = cf.removeprefix("$control.")
                    if control_options and cid in control_options:
                        valid_sr_fields.update(control_options[cid])
                else:
                    valid_sr_fields.add(cf)
            clean_sr: dict[str, Any] = {}
            for sr_k, sr_v in raw_sr.items():
                if not isinstance(sr_k, str) or not sr_k.strip() or _has_disallowed_control(sr_k):
                    raise PackageError(
                        f"View '{view_id}' table '{bid}' summary_row keys must be non-empty column field strings"
                    )
                k_clean = sr_k.strip()
                if k_clean.startswith("$control."):
                    raise PackageError(
                        f"View '{view_id}' table '{bid}' summary_row cannot use '{k_clean}'; "
                        "key summary_row by concrete option column names instead (e.g. {\"rev\": 250000, \"cnt\": 5})"
                    )
                if k_clean in clean_sr:
                    raise PackageError(
                        f"View '{view_id}' table '{bid}' summary_row contains duplicate key '{k_clean}'"
                    )
                if k_clean not in valid_sr_fields:
                    raise PackageError(
                        f"View '{view_id}' table '{bid}' summary_row key '{k_clean}' must match a column in "
                        f"table.columns[].field ({', '.join(c['field'] for c in out['columns'])}) — summary_row "
                        "maps concrete column field names to precomputed scalar values (e.g. {\"col\": value})"
                    )
                if sr_v is not None:
                    if isinstance(sr_v, bool) or not isinstance(sr_v, (str, int, float)):
                        raise PackageError(
                            f"View '{view_id}' table '{bid}' summary_row['{k_clean}'] must be a precomputed scalar "
                            "(string, finite number, or null)"
                        )
                    if isinstance(sr_v, float) and not math.isfinite(sr_v):
                        raise PackageError(
                            f"View '{view_id}' table '{bid}' summary_row['{k_clean}'] must be a finite number"
                        )
                    if isinstance(sr_v, str):
                        if len(sr_v) > MAX_STRING_PARAM_CHARS:
                            raise PackageError(
                                f"View '{view_id}' table '{bid}' summary_row['{k_clean}'] must be at most "
                                f"{MAX_STRING_PARAM_CHARS} characters"
                            )
                        if _has_disallowed_control(sr_v):
                            raise PackageError(
                                f"View '{view_id}' table '{bid}' summary_row['{k_clean}'] contains disallowed control characters"
                            )
                clean_sr[k_clean] = sr_v
            out["summary_row"] = clean_sr

    elif bkind == "callout":
        tpl = _clean_text(blk.get("template"), field=f"callout '{bid}' template", max_len=2000, allow_newlines=True)
        remainder = _CALLOUT_TOKEN_RE.sub("", tpl)
        if "{{" in remainder or "}}" in remainder:
            raise PackageError(
                f"View '{view_id}' callout '{bid}' template has unclosed '{{{{' or unmatched '}}}}' token"
            )
        for tok_m in _CALLOUT_TOKEN_RE.finditer(tpl):
            expr = tok_m.group(1).strip()
            ds_m = _CALLOUT_DS_EXPR_RE.fullmatch(expr)
            if ds_m:
                ds_ref = ds_m.group(1)
                fmt = ds_m.group(4)
                if (
                    ds_ref not in view_datasets
                    and ds_ref not in package_queries
                    and ds_ref not in engine_output_ids
                    and ds_ref not in base_dataset_ids
                ):
                    if ds_ref in BASE_DATASET_IDS:
                        metric_nm = ds_ref.split(":", 1)[1]
                        raise PackageError(
                            f"View '{view_id}' callout '{bid}' template references built-in dataset '{ds_ref}', "
                            f"which requires extends='sales_analytics@v1' or '{metric_nm}' in starter_metrics"
                        )
                    raise PackageError(
                        f"View '{view_id}' callout '{bid}' template references undeclared dataset '{ds_ref}'"
                    )
                if ds_ref not in view_datasets and ds_ref in package_queries:
                    referenced_pkg_queries.add(ds_ref)
                if fmt is not None and fmt not in CALLOUT_FORMATS:
                    raise PackageError(
                        f"View '{view_id}' callout '{bid}' template has invalid format {fmt!r}; "
                        f"allowed: {', '.join(sorted(CALLOUT_FORMATS))}"
                    )
                continue
            bare_m = _CALLOUT_BARE_EXPR_RE.fullmatch(expr)
            if bare_m:
                fmt = bare_m.group(2)
                if fmt is not None and fmt not in CALLOUT_FORMATS:
                    raise PackageError(
                        f"View '{view_id}' callout '{bid}' template has invalid format {fmt!r}; "
                        f"allowed: {', '.join(sorted(CALLOUT_FORMATS))}"
                    )
                continue
            raise PackageError(
                f"View '{view_id}' callout '{bid}' template has invalid token '{{{{{expr}}}}}'; "
                "expected {{col}}, {{ds.col}}, or {{ds[0].col}} with optional |format"
            )
        if blk.get("tone") is not None and blk["tone"] not in TONE_VALUES:
            raise PackageError(
                f"View '{view_id}' callout '{bid}' has invalid tone {blk['tone']!r}; "
                f"allowed: {', '.join(sorted(TONE_VALUES))}"
            )

    elif bkind == "custom_sandbox":
        if "html" not in blk or not isinstance(blk["html"], str):
            raise PackageError(f"View '{view_id}' custom_sandbox '{bid}' must include an 'html' string")
        html = blk["html"]
        css = blk.get("css", "")
        js = blk.get("js", "")
        if not isinstance(css, str):
            raise PackageError(f"View '{view_id}' custom_sandbox '{bid}' css must be a string")
        if not isinstance(js, str):
            raise PackageError(f"View '{view_id}' custom_sandbox '{bid}' js must be a string")
        if "\x00" in html or "\x00" in css or "\x00" in js:
            raise PackageError(f"View '{view_id}' custom_sandbox '{bid}' contains disallowed NUL bytes")
        try:
            blk_bytes = len(html.encode("utf-8")) + len(css.encode("utf-8")) + len(js.encode("utf-8"))
        except UnicodeError:
            raise PackageError(f"View '{view_id}' custom_sandbox '{bid}' contains invalid Unicode") from None
        if blk_bytes > MAX_VIEW_BYTES:
            raise PackageError(
                f"View '{view_id}' custom_sandbox '{bid}' exceeds the {MAX_VIEW_BYTES // 1024} KiB combined html+css+js limit ({blk_bytes} bytes)"
            )
        if blk.get("height") is not None:
            ht = blk["height"]
            if isinstance(ht, bool) or not isinstance(ht, int) or ht < 50:
                raise PackageError(f"View '{view_id}' custom_sandbox '{bid}' height must be an integer >= 50")
        for ref_key in ("datasets", "query_refs"):
            if blk.get(ref_key) is not None:
                refs = blk[ref_key]
                if not isinstance(refs, list) or not all(isinstance(r, str) and r.strip() for r in refs):
                    raise PackageError(
                        f"View '{view_id}' custom_sandbox '{bid}' {ref_key} must be a list of strings"
                    )
                clean_refs: list[str] = []
                for r in refs:
                    r_clean = r.strip()
                    if ref_key == "datasets":
                        if (
                            r_clean not in view_datasets
                            and r_clean not in package_queries
                            and r_clean not in engine_output_ids
                            and r_clean not in base_dataset_ids
                        ):
                            if r_clean in BASE_DATASET_IDS:
                                metric_nm = r_clean.split(":", 1)[1]
                                raise PackageError(
                                    f"View '{view_id}' custom_sandbox '{bid}' references built-in dataset '{r_clean}', "
                                    f"which requires extends='sales_analytics@v1' or '{metric_nm}' in starter_metrics"
                                )
                            raise PackageError(
                                f"View '{view_id}' custom_sandbox '{bid}' references undeclared dataset '{r_clean}'"
                            )
                        if r_clean not in view_datasets and r_clean in package_queries:
                            referenced_pkg_queries.add(r_clean)
                    else:
                        if r_clean not in package_queries:
                            raise PackageError(
                                f"View '{view_id}' custom_sandbox '{bid}' references undeclared query '{r_clean}'"
                            )
                        referenced_pkg_queries.add(r_clean)
                    clean_refs.append(r_clean)
                out[ref_key] = clean_refs
        if blk.get("geo_packs") is not None:
            gp = blk["geo_packs"]
            if not isinstance(gp, list) or not all(
                isinstance(p, str) and p.strip() and (VIEW_ID_RE.fullmatch(p.strip()) or QUERY_NAME_RE.fullmatch(p.strip()))
                for p in gp
            ):
                raise PackageError(
                    f"View '{view_id}' custom_sandbox '{bid}' geo_packs must be a list of map identifiers"
                )
            out["geo_packs"] = [p.strip() for p in gp]
        out["css"] = css
        out["js"] = js

    elif bkind == "editorial_html":
        if "html" not in blk or not isinstance(blk["html"], str) or not blk["html"].strip():
            raise PackageError(f"View '{view_id}' editorial_html '{bid}' must include a non-empty 'html' string")
        html = blk["html"]
        css = blk.get("css", "")
        if css is None:
            css = ""
        if not isinstance(css, str):
            raise PackageError(f"View '{view_id}' editorial_html '{bid}' css must be a string")
        if "\x00" in html or "\x00" in css:
            raise PackageError(f"View '{view_id}' editorial_html '{bid}' contains disallowed NUL bytes")
        try:
            blk_bytes = len(html.encode("utf-8")) + len(css.encode("utf-8"))
        except UnicodeError:
            raise PackageError(f"View '{view_id}' editorial_html '{bid}' contains invalid Unicode") from None
        if blk_bytes > MAX_VIEW_BYTES:
            raise PackageError(
                f"View '{view_id}' editorial_html '{bid}' exceeds the {MAX_VIEW_BYTES // 1024} KiB combined html+css limit ({blk_bytes} bytes)"
            )
        if blk.get("height") is not None:
            ht = blk["height"]
            if isinstance(ht, bool) or not isinstance(ht, int) or ht < 50:
                raise PackageError(f"View '{view_id}' editorial_html '{bid}' height must be an integer >= 50")
        for ref_key in ("datasets", "query_refs"):
            if blk.get(ref_key) is not None:
                refs = blk[ref_key]
                if not isinstance(refs, list) or not all(isinstance(r, str) and r.strip() for r in refs):
                    raise PackageError(
                        f"View '{view_id}' editorial_html '{bid}' {ref_key} must be a list of strings"
                    )
                clean_refs: list[str] = []
                for r in refs:
                    r_clean = r.strip()
                    if ref_key == "datasets":
                        if (
                            r_clean not in view_datasets
                            and r_clean not in package_queries
                            and r_clean not in engine_output_ids
                            and r_clean not in base_dataset_ids
                        ):
                            if r_clean in BASE_DATASET_IDS:
                                metric_nm = r_clean.split(":", 1)[1]
                                raise PackageError(
                                    f"View '{view_id}' editorial_html '{bid}' references built-in dataset '{r_clean}', "
                                    f"which requires extends='sales_analytics@v1' or '{metric_nm}' in starter_metrics"
                                )
                            raise PackageError(
                                f"View '{view_id}' editorial_html '{bid}' references undeclared dataset '{r_clean}'"
                            )
                        if r_clean not in view_datasets and r_clean in package_queries:
                            referenced_pkg_queries.add(r_clean)
                    else:
                        if r_clean not in package_queries:
                            raise PackageError(
                                f"View '{view_id}' editorial_html '{bid}' references undeclared query '{r_clean}'"
                            )
                        referenced_pkg_queries.add(r_clean)
                    clean_refs.append(r_clean)
                out[ref_key] = clean_refs
        if blk.get("geo_packs") is not None:
            gp = blk["geo_packs"]
            if not isinstance(gp, list) or not all(
                isinstance(p, str) and p.strip() and (VIEW_ID_RE.fullmatch(p.strip()) or QUERY_NAME_RE.fullmatch(p.strip()))
                for p in gp
            ):
                raise PackageError(
                    f"View '{view_id}' editorial_html '{bid}' geo_packs must be a list of map identifiers"
                )
            out["geo_packs"] = [p.strip() for p in gp]
        blk_label = f"View '{view_id}' editorial_html block '{bid}'"
        validate_html_css_security(html, css, label=blk_label)
        tag_refs = _validate_editorial_tags(
            html,
            view_id=view_id,
            label=blk_label,
            available_datasets=set(view_datasets.keys()) | set(engine_output_ids) | set(base_dataset_ids),
            available_queries=set(package_queries.keys()),
            available_starter_metrics=available_starter_metrics,
        )
        for ds_ref in tag_refs["datasets"]:
            if ds_ref not in view_datasets and ds_ref in package_queries:
                referenced_pkg_queries.add(ds_ref)
        out["css"] = css
        out.pop("js", None)

    return out, referenced_pkg_queries


def validate_spec(
    spec: Any,
    *,
    sql_validator: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Validate and canonicalize a Package v2 spec dictionary."""
    if not isinstance(spec, Mapping):
        raise PackageError("Package v2 spec must be an object")

    unknown = sorted(set(spec.keys()) - SPEC_FIELD_SET)
    if unknown:
        raise PackageError(
            f"Unknown Package v2 spec field(s): {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(SPEC_FIELD_SET))}"
        )

    schema_version = spec.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != SCHEMA_VERSION:
        raise PackageError("Package v2 spec requires schema_version == 2")

    title = _clean_text(spec.get("title"), field="title", max_len=MAX_TITLE_CHARS)
    summary = _clean_text(spec.get("summary"), field="summary", max_len=MAX_SUMMARY_CHARS, allow_newlines=True)

    raw_extends = spec.get("extends")
    if raw_extends is None:
        extends = None
    else:
        if not isinstance(raw_extends, str) or not CITATION_RE.fullmatch(raw_extends):
            raise PackageError(
                "extends must be a valid package citation such as 'sales_analytics@v1' or '<workspace_pkg>@v1'"
            )
        if raw_extends.split("@", 1)[0] in {"quota_pacing", "pipeline_coverage"}:
            raise PackageError(
                f"Retired starter wrapper {raw_extends!r} is not supported in ForkOps Core v1; extend 'sales_analytics@v1' instead."
            )
        extends = raw_extends

    default_parent = extends or DEFAULT_PARENT
    raw_parent = spec.get("parent", default_parent)
    if raw_parent is None:
        parent = default_parent
    else:
        if not isinstance(raw_parent, str) or not CITATION_RE.fullmatch(raw_parent):
            raise PackageError("parent must be an exact package citation such as sales_analytics@v1")
        parent = raw_parent

    base_views = _validate_base_views(spec.get("base_views"), extends=extends)
    theme = validate_theme(spec.get("theme"))
    raw_wtu = spec.get("when_to_use")
    when_to_use = (
        None
        if raw_wtu is None
        else _clean_text(raw_wtu, field="when_to_use", max_len=MAX_WHEN_TO_USE_CHARS, allow_newlines=True)
    )
    config = _validate_config(spec.get("config"))

    raw_pipeline = spec.get("pipeline")
    if raw_pipeline is None:
        pipeline = None
    else:
        pipeline = _clean_text(raw_pipeline, field="pipeline", max_len=MAX_PIPELINE_CHARS)

    # Validate starter_metrics.
    raw_starter = spec.get("starter_metrics", [])
    if raw_starter is None:
        raw_starter = []
    if not isinstance(raw_starter, list):
        raise PackageError("starter_metrics must be a list of starter metric IDs")
    starter_metrics: list[str] = []
    seen_metrics: set[str] = set()
    for metric in raw_starter:
        if not isinstance(metric, str) or metric not in STARTER_METRIC_SET:
            raise PackageError(
                f"Unknown starter metric {metric!r}; allowed: {', '.join(STARTER_METRICS)}"
            )
        if metric in seen_metrics:
            raise PackageError(f"Duplicate starter metric '{metric}'")
        seen_metrics.add(metric)
        starter_metrics.append(metric)

    # Validate params (before queries so query placeholder cross-checking knows declared params).
    raw_params = spec.get("params", [])
    if raw_params is None:
        raw_params = []
    if not isinstance(raw_params, list):
        raise PackageError("params must be a list")
    if len(raw_params) > MAX_PARAMS:
        raise PackageError(f"Package v2 supports at most {MAX_PARAMS} parameters")

    params: list[dict[str, Any]] = []
    param_names: set[str] = set()
    param_types: dict[str, str] = {}
    param_views_map: dict[str, list[str] | None] = {}
    for idx, item in enumerate(raw_params):
        if not isinstance(item, Mapping):
            raise PackageError(f"params[{idx}] must be an object")
        extra_p = sorted(set(item.keys()) - PARAM_FIELD_SET)
        if extra_p:
            raise PackageError(
                f"Unknown field(s) in params[{idx}]: {', '.join(extra_p)}; "
                f"allowed: {', '.join(sorted(PARAM_FIELD_SET))}"
            )
        pname = item.get("name")
        if not isinstance(pname, str) or not PARAM_NAME_RE.fullmatch(pname):
            raise PackageError(f"params[{idx}].name must be a valid identifier")
        if pname in param_names:
            raise PackageError(f"Duplicate parameter name '{pname}'")
        param_names.add(pname)
        plabel = _clean_text(item.get("label"), field=f"params[{idx}].label", max_len=MAX_LABEL_CHARS)
        ptype = item.get("type")
        if not isinstance(ptype, str) or ptype not in PARAM_TYPES:
            raise PackageError(
                f"Parameter '{pname}' has invalid type {ptype!r}; allowed: {', '.join(sorted(PARAM_TYPES))}"
            )
        param_types[pname] = ptype
        pdefault = validate_param_value(pname, ptype, item.get("default"))
        opt_query = item.get("options_query")
        if opt_query is not None:
            if not isinstance(opt_query, str) or not QUERY_NAME_RE.fullmatch(opt_query):
                raise PackageError(
                    f"Parameter '{pname}' options_query must name a declared query in spec.queries"
                )
        has_scope = "scope" in item and item["scope"] is not None
        pscope = "global"
        if has_scope:
            raw_scope = item["scope"]
            if not isinstance(raw_scope, str) or raw_scope not in PARAM_SCOPES:
                raise PackageError(
                    f"Parameter '{pname}' scope must be one of: {', '.join(sorted(PARAM_SCOPES))}"
                )
            pscope = raw_scope
        has_views = "views" in item and item["views"] is not None
        pviews: list[str] | None = None
        if has_views:
            raw_pviews = item["views"]
            if not isinstance(raw_pviews, list) or not all(
                isinstance(v, str) and VIEW_ID_RE.fullmatch(v) for v in raw_pviews
            ):
                raise PackageError(f"Parameter '{pname}' views must be a list of valid view ids")
            seen_pv: set[str] = set()
            pviews = []
            for v in raw_pviews:
                if v not in seen_pv:
                    seen_pv.add(v)
                    pviews.append(v)
            if pscope == "global" and pviews:
                raise PackageError(f"Global parameter '{pname}' cannot restrict views; set scope to 'view'")
        param_views_map[pname] = pviews

        entry: dict[str, Any] = {
            "name": pname,
            "label": plabel,
            "type": ptype,
            "default": pdefault,
            "options_query": opt_query,
        }
        if has_scope:
            entry["scope"] = pscope
        if has_views and pviews is not None:
            entry["views"] = pviews
        params.append(entry)

    # Validate package-level queries.
    raw_queries = spec.get("queries", {})
    if raw_queries is None:
        raw_queries = {}
    if not isinstance(raw_queries, Mapping):
        raise PackageError("queries must be an object mapping query names to query definitions")
    if len(raw_queries) > MAX_QUERIES:
        raise PackageError(f"Package v2 supports at most {MAX_QUERIES} SQL queries")

    validator = sql_validator or _default_sql_validator
    queries: dict[str, dict[str, Any]] = {}
    for qname, qdef in raw_queries.items():
        queries[qname] = _validate_query_def(
            qname,
            qdef,
            validator=validator,
            param_names=param_names,
            param_types=param_types,
            allowed_fields=QUERY_FIELD_SET,
            kind_label="query",
        )

    # Cross-check options_query references against declared queries.
    for p in params:
        opt_q = p["options_query"]
        if opt_q is not None and opt_q not in queries:
            raise PackageError(
                f"Parameter '{p['name']}' references undeclared options_query '{opt_q}'"
            )

    # Validate views (both legacy/Tier-2 sandbox and Wave 4 declarative blocks).
    base_engine = get_base_engine(extends)
    engine_output_ids: frozenset[str] = frozenset(
        str(o["id"]) for o in (base_engine.outputs_schema if base_engine else ()) if isinstance(o, Mapping) and o.get("id")
    )
    base_dataset_ids: frozenset[str] = (
        BASE_DATASET_IDS
        if extends == "sales_analytics@v1"
        else frozenset(f"base:{m}" for m in starter_metrics if f"base:{m}" in BASE_DATASET_IDS)
    )
    available_starter_metrics: frozenset[str] = (
        STARTER_METRIC_SET if extends == "sales_analytics@v1" else frozenset(starter_metrics)
    )
    raw_views = spec.get("views")
    if extends is not None:
        if raw_views is None:
            raw_views = []
        if not isinstance(raw_views, list) or not (0 <= len(raw_views) <= MAX_VIEWS):
            raise PackageError(
                f"Package v2 extending {extends} supports between 0 and {MAX_VIEWS} views"
            )
    else:
        if not isinstance(raw_views, list) or not (1 <= len(raw_views) <= MAX_VIEWS):
            raise PackageError(f"Package v2 requires between 1 and {MAX_VIEWS} views")

    views: list[dict[str, Any]] = []
    seen_view_ids: set[str] = set()
    total_view_datasets = 0
    for idx, view in enumerate(raw_views):
        if not isinstance(view, Mapping):
            raise PackageError(f"views[{idx}] must be an object")
        extra_v = sorted(set(view.keys()) - VIEW_FIELD_SET)
        if extra_v:
            raise PackageError(
                f"Unknown field(s) in views[{idx}]: {', '.join(extra_v)}; "
                f"allowed: {', '.join(sorted(VIEW_FIELD_SET))}"
            )
        vid = view.get("id")
        if not isinstance(vid, str) or not VIEW_ID_RE.fullmatch(vid):
            raise PackageError(f"views[{idx}].id must be a lowercase slug identifier")
        if vid in seen_view_ids:
            raise PackageError(f"Duplicate view id '{vid}'")
        seen_view_ids.add(vid)
        vtitle = _clean_text(view.get("title"), field=f"views[{idx}].title", max_len=MAX_LABEL_CHARS)

        has_explicit_mode = "mode" in view and view["mode"] is not None
        if has_explicit_mode:
            raw_mode = view["mode"]
            if not isinstance(raw_mode, str) or raw_mode not in VIEW_MODES:
                raise PackageError(
                    f"View '{vid}' mode must be one of: {', '.join(sorted(VIEW_MODES))}"
                )
            eff_mode = raw_mode
        else:
            eff_mode = "blocks" if ("blocks" in view and view["blocks"] is not None) else "sandbox"

        # Validate common optional Wave 4 fields (datasets, query_refs, params, local_controls).
        has_datasets = "datasets" in view and view["datasets"] is not None
        view_datasets: dict[str, dict[str, Any]] = {}
        if has_datasets:
            raw_ds = view["datasets"]
            if not isinstance(raw_ds, Mapping):
                raise PackageError(f"View '{vid}' datasets must be an object")
            if len(raw_ds) > MAX_VIEW_DATASETS:
                raise PackageError(
                    f"View '{vid}' supports at most {MAX_VIEW_DATASETS} datasets"
                )
            for ds_name, ds_def in raw_ds.items():
                view_datasets[ds_name] = _validate_query_def(
                    ds_name,
                    ds_def,
                    validator=validator,
                    param_names=param_names,
                    param_types=param_types,
                    allowed_fields=DATASET_FIELD_SET,
                    kind_label=f"view '{vid}' dataset",
                )
        total_view_datasets += len(view_datasets)

        has_query_refs = "query_refs" in view and view["query_refs"] is not None
        view_query_refs: list[str] = []
        if has_query_refs:
            raw_qrefs = view["query_refs"]
            if not isinstance(raw_qrefs, list):
                raise PackageError(f"View '{vid}' query_refs must be a list of query names")
            seen_qr: set[str] = set()
            for qref in raw_qrefs:
                if not isinstance(qref, str) or qref not in queries:
                    raise PackageError(f"View '{vid}' query_refs references undeclared query {qref!r}")
                if qref not in seen_qr:
                    seen_qr.add(qref)
                    view_query_refs.append(qref)

        has_view_params = "params" in view and view["params"] is not None
        view_params: list[str] = []
        if has_view_params:
            raw_vp = view["params"]
            if not isinstance(raw_vp, list):
                raise PackageError(f"View '{vid}' params must be a list of parameter names")
            seen_vp: set[str] = set()
            for vp in raw_vp:
                if not isinstance(vp, str) or vp not in param_names:
                    raise PackageError(f"View '{vid}' params references undeclared parameter {vp!r}")
                allowed_views = param_views_map.get(vp)
                if allowed_views is not None and vid not in allowed_views:
                    raise PackageError(
                        f"View '{vid}' references parameter '{vp}' which is restricted to views {allowed_views}"
                    )
                if vp not in seen_vp:
                    seen_vp.add(vp)
                    view_params.append(vp)

        has_local_controls = "local_controls" in view and view["local_controls"] is not None
        local_controls: list[dict[str, Any]] = []
        if has_local_controls:
            local_controls = _validate_local_controls(view["local_controls"], view_id=vid)
        control_ids = {c["id"] for c in local_controls}
        control_options = {
            c["id"]: {str(o["value"]).strip() for o in (c.get("options") or [])}
            for c in local_controls
        }

        has_view_geo_packs = "geo_packs" in view and view["geo_packs"] is not None
        view_geo_packs: list[str] = []
        if has_view_geo_packs:
            raw_gp = view["geo_packs"]
            if not isinstance(raw_gp, list) or not all(
                isinstance(p, str) and p.strip() and (VIEW_ID_RE.fullmatch(p.strip()) or QUERY_NAME_RE.fullmatch(p.strip()))
                for p in raw_gp
            ):
                raise PackageError(f"View '{vid}' geo_packs must be a list of map identifiers")
            view_geo_packs = [p.strip() for p in raw_gp]

        if eff_mode == "sandbox":
            if "blocks" in view and view["blocks"] is not None:
                raise PackageError(f"Sandbox view '{vid}' cannot declare 'blocks'; set mode to 'blocks'")
            if "html" not in view or not isinstance(view["html"], str):
                raise PackageError(f"View '{vid}' must include an 'html' string")
            html = view["html"]
            css = view.get("css", "")
            js = view.get("js", "")
            if not isinstance(css, str):
                raise PackageError(f"View '{vid}' css must be a string")
            if not isinstance(js, str):
                raise PackageError(f"View '{vid}' js must be a string")
            if "\x00" in html or "\x00" in css or "\x00" in js:
                raise PackageError(f"View '{vid}' contains disallowed NUL bytes")
            try:
                view_bytes = len(html.encode("utf-8")) + len(css.encode("utf-8")) + len(js.encode("utf-8"))
            except UnicodeError:
                raise PackageError(f"View '{vid}' contains invalid Unicode") from None
            if view_bytes > MAX_VIEW_BYTES:
                raise PackageError(
                    f"View '{vid}' exceeds the {MAX_VIEW_BYTES // 1024} KiB combined html+css+js limit ({view_bytes} bytes)"
                )
            if len(set(view_datasets.keys()) | set(view_query_refs)) > MAX_VIEW_DATASETS:
                raise PackageError(
                    f"View '{vid}' references more than {MAX_VIEW_DATASETS} datasets/queries"
                )
            # Preserve exact legacy dict shape {id, title, html, css, js} when mode & Wave 4 keys are omitted.
            if extends == "sales_analytics@v1" and vid == "sales_analytics":
                raise PackageError(
                    "Custom view id 'sales_analytics' is reserved for composable mode='blocks' views when extends is 'sales_analytics@v1'"
                )
            v_entry: dict[str, Any] = {
                "id": vid,
                "title": vtitle,
            }
            if has_explicit_mode:
                v_entry["mode"] = "sandbox"
            v_entry["html"] = html
            v_entry["css"] = css
            v_entry["js"] = js
        elif eff_mode == "editorial":
            if "blocks" in view and view["blocks"] is not None:
                raise PackageError(
                    f"Editorial view '{vid}' cannot declare 'blocks'; set mode to 'blocks' or use editorial_html blocks"
                )
            if "js" in view and view["js"] is not None:
                raw_js = view["js"]
                if not isinstance(raw_js, str) or raw_js.strip():
                    raise PackageError(
                        f"Editorial view '{vid}' cannot contain JavaScript; "
                        "use <fo-viz>, <fo-val>, and <fo-table> tags or set mode='sandbox'."
                    )
            if "html" not in view or not isinstance(view["html"], str) or not view["html"].strip():
                raise PackageError(f"Editorial view '{vid}' must include a non-empty 'html' string")
            html = view["html"]
            css = view.get("css", "")
            if css is None:
                css = ""
            if not isinstance(css, str):
                raise PackageError(f"Editorial view '{vid}' css must be a string")
            if "\x00" in html or "\x00" in css:
                raise PackageError(f"Editorial view '{vid}' contains disallowed NUL bytes")
            try:
                view_bytes = len(html.encode("utf-8")) + len(css.encode("utf-8"))
            except UnicodeError:
                raise PackageError(f"Editorial view '{vid}' contains invalid Unicode") from None
            if view_bytes > MAX_VIEW_BYTES:
                raise PackageError(
                    f"Editorial view '{vid}' exceeds the {MAX_VIEW_BYTES // 1024} KiB combined html+css limit ({view_bytes} bytes)"
                )
            if extends == "sales_analytics@v1" and vid == "sales_analytics":
                raise PackageError(
                    "Custom view id 'sales_analytics' is reserved for composable mode='blocks' views when extends is 'sales_analytics@v1'"
                )
            ed_label = f"Editorial view '{vid}'"
            validate_html_css_security(html, css, label=ed_label)
            ed_tag_refs = _validate_editorial_tags(
                html,
                view_id=vid,
                label=ed_label,
                available_datasets=set(view_datasets.keys()) | set(engine_output_ids) | set(base_dataset_ids),
                available_queries=set(queries.keys()),
                available_starter_metrics=available_starter_metrics,
            )
            tag_pkg_refs = {
                ds_ref
                for ds_ref in ed_tag_refs["datasets"]
                if ds_ref not in view_datasets and ds_ref in queries
            }
            if len(set(view_datasets.keys()) | set(view_query_refs) | tag_pkg_refs) > MAX_VIEW_DATASETS:
                raise PackageError(
                    f"Editorial view '{vid}' references more than {MAX_VIEW_DATASETS} datasets/queries"
                )
            v_entry = {
                "id": vid,
                "title": vtitle,
                "mode": "editorial",
                "html": html,
                "css": css,
            }
        else:
            for legacy_key in ("html", "css", "js"):
                if legacy_key in view and view[legacy_key] is not None:
                    raise PackageError(
                        f"Blocks view '{vid}' cannot declare top-level '{legacy_key}'; use a custom_sandbox or editorial_html block"
                    )
            raw_blocks = view.get("blocks")
            if not isinstance(raw_blocks, list) or not (1 <= len(raw_blocks) <= MAX_BLOCKS_PER_VIEW):
                raise PackageError(
                    f"Blocks view '{vid}' requires between 1 and {MAX_BLOCKS_PER_VIEW} blocks"
                )
            blocks: list[dict[str, Any]] = []
            seen_block_ids: set[str] = set()
            referenced_pkg_queries: set[str] = set(view_query_refs)
            for bidx, blk in enumerate(raw_blocks):
                cblk, blk_pkg_refs = _validate_block(
                    blk,
                    idx=bidx,
                    view_id=vid,
                    seen_ids=seen_block_ids,
                    view_datasets=view_datasets,
                    package_queries=queries,
                    control_ids=control_ids,
                    control_options=control_options,
                    engine_output_ids=engine_output_ids,
                    base_dataset_ids=base_dataset_ids,
                    available_starter_metrics=available_starter_metrics,
                )
                referenced_pkg_queries.update(blk_pkg_refs)
                blocks.append(cblk)
            if len(set(view_datasets.keys()) | referenced_pkg_queries) > MAX_VIEW_DATASETS:
                raise PackageError(
                    f"View '{vid}' exceeds the maximum of {MAX_VIEW_DATASETS} datasets per view"
                )
            v_entry = {
                "id": vid,
                "title": vtitle,
                "mode": "blocks",
                "blocks": blocks,
            }

        if has_local_controls:
            v_entry["local_controls"] = local_controls
        if has_datasets:
            v_entry["datasets"] = view_datasets
        if has_query_refs:
            v_entry["query_refs"] = view_query_refs
        if has_view_params:
            v_entry["params"] = view_params
        if has_view_geo_packs:
            v_entry["geo_packs"] = view_geo_packs
        if "collapsible" in view and view["collapsible"] is not None:
            if not isinstance(view["collapsible"], bool):
                raise PackageError(f"View '{vid}' collapsible must be a boolean")
            v_entry["collapsible"] = view["collapsible"]
        if "hidden" in view and view["hidden"] is not None:
            if not isinstance(view["hidden"], bool):
                raise PackageError(f"View '{vid}' hidden must be a boolean")
            if view["hidden"] is True:
                v_entry["hidden"] = True
        views.append(v_entry)

    visible_custom_views = [v for v in views if v.get("hidden") is not True]
    if extends is None and not visible_custom_views:
        raise PackageError("At least one view must remain visible")
    if extends == "sales_analytics@v1":
        bv_eff = base_views if isinstance(base_views, Mapping) else {}
        if "enabled" in bv_eff:
            vis_base = [m for m in bv_eff["enabled"] if m not in set(bv_eff.get("hidden") or ())]
        else:
            vis_base = [m for m in DEFAULT_BASE_SECTIONS if m not in set(bv_eff.get("hidden") or ())]
        if not vis_base and not visible_custom_views:
            raise PackageError("base_views must leave at least one Sales Analytics view or custom view visible")

    if len(queries) + total_view_datasets > MAX_QUERIES:
        raise PackageError(
            f"Package v2 supports at most {MAX_QUERIES} SQL queries and view datasets combined"
        )

    all_query_names: dict[str, Any] = dict(queries)
    for v in views:
        for ds_name, ds_def in (v.get("datasets") or {}).items():
            all_query_names.setdefault(ds_name, ds_def)

    # Validate outputs, workflows, and scenarios (outputs/workflows can reference package queries or view datasets).
    outputs = _validate_outputs(spec.get("outputs"), queries=all_query_names)
    workflows = _validate_workflows(spec.get("workflows"), queries=queries, views=views)
    scenarios = _validate_scenarios(spec.get("scenarios"))

    if extends == "sales_analytics@v1":
        if config is not None:
            try:
                resolve_revenue_pulse_config(config)
            except ValueError as exc:
                raise PackageError(f"Invalid Sales Analytics config: {exc}") from None
        for scen in scenarios or ():
            if scen.get("config") is not None:
                merged_scen_cfg = deep_merge_config(config or {}, scen["config"])
                try:
                    resolve_revenue_pulse_config(merged_scen_cfg)
                except ValueError as exc:
                    raise PackageError(
                        f"Scenario '{scen['id']}' has invalid Sales Analytics config: {exc}"
                    ) from None
    elif get_base_engine(extends) is not None:
        for cfg_label, cfg_obj in [
            ("config", config),
            *((f"scenarios[{s['id']!r}].config", s.get("config")) for s in (scenarios or ())),
        ]:
            if isinstance(cfg_obj, Mapping) and cfg_obj.get("deal_filter_query") is not None:
                try:
                    validate_hook_query_ref(cfg_obj["deal_filter_query"], f"{cfg_label}.deal_filter_query")
                except ValueError as exc:
                    raise PackageError(str(exc)) from None
            if isinstance(cfg_obj, Mapping) and cfg_obj.get("custom_play_queries") is not None:
                raw_cpq = cfg_obj["custom_play_queries"]
                if not isinstance(raw_cpq, list) or len(raw_cpq) > 12:
                    raise PackageError(f"{cfg_label}.custom_play_queries must be a list of at most 12 query slugs")
                for cp_idx, cp_ref in enumerate(raw_cpq):
                    try:
                        validate_hook_query_ref(cp_ref, f"{cfg_label}.custom_play_queries[{cp_idx}]")
                    except ValueError as exc:
                        raise PackageError(str(exc)) from None

    # Validate that every SQL compute hook query_ref declared in config / scenarios[] exists in spec.queries.
    for hook in extract_spec_config_sql_hooks({"extends": extends, "config": config, "scenarios": scenarios}):
        if hook.query_ref not in queries:
            raise PackageError(
                f"{hook.target_label} references undeclared package query '{hook.query_ref}'; "
                "declare it in spec.queries (via upsert_query) first."
            )

    # Validate bounded declarative YAML rules (Gate 1 anti-bloat guard) and engine-declared SQL slots.
    step_contracts = base_engine.steps if base_engine is not None and base_engine.steps else None
    slot_contracts = (
        base_engine.slot_contracts
        if base_engine is not None and base_engine.slot_contracts
        else None
    )
    raw_rules = spec.get("rules")
    validated_rules = (
        validate_rules(raw_rules, step_contracts=step_contracts)
        if raw_rules is not None
        else []
    )
    raw_slots = spec.get("slots")
    validated_slots = (
        validate_slot_bindings(
            raw_slots,
            queries=queries,
            slot_contracts=slot_contracts,
            target_prefix="slots",
        )
        if raw_slots is not None
        else {}
    )
    if isinstance(config, Mapping) and config.get("slots") is not None:
        validate_slot_bindings(
            config["slots"],
            queries=queries,
            slot_contracts=slot_contracts,
            target_prefix="config.slots",
        )
    for scen in scenarios or ():
        scen_cfg = scen.get("config")
        if isinstance(scen_cfg, Mapping) and scen_cfg.get("slots") is not None:
            validate_slot_bindings(
                scen_cfg["slots"],
                queries=queries,
                slot_contracts=slot_contracts,
                target_prefix=f"scenarios[{scen['id']!r}].config.slots",
            )

    canonical: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "title": title,
        "summary": summary,
        "parent": parent,
        "pipeline": pipeline,
        "params": params,
        "starter_metrics": starter_metrics,
        "queries": queries,
        "views": views,
        "extends": extends,
        "base_views": base_views,
        "theme": theme,
        "when_to_use": when_to_use,
        "config": config,
        "outputs": outputs,
        "workflows": workflows,
        "scenarios": scenarios,
    }
    if validated_rules:
        canonical["rules"] = validated_rules
    if validated_slots:
        canonical["slots"] = validated_slots

    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_SPEC_BYTES:
        raise PackageError(
            f"Package v2 spec exceeds the {MAX_SPEC_BYTES // 1024} KiB serialized limit ({len(encoded)} bytes)"
        )
    return canonical


_JS_MULTI_OPS: tuple[str, ...] = (
    ">>>=",
    "===",
    "!==",
    "??=",
    "&&=",
    "||=",
    "**=",
    "<<=",
    ">>=",
    "...",
    ">>>",
    "==",
    "!=",
    "<=",
    ">=",
    "=>",
    "&&",
    "||",
    "??",
    "?.",
    "++",
    "--",
    "**",
    "<<",
    ">>",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "&=",
    "|=",
    "^=",
)
_JS_REGEX_PREV_KEYWORDS: frozenset[str] = frozenset({
    "return",
    "case",
    "throw",
    "typeof",
    "void",
    "delete",
    "in",
    "instanceof",
    "new",
    "await",
    "yield",
    "else",
    "do",
    "export",
    "default",
    "of",
})
_JS_REGEX_PREV_TOKENS: frozenset[str] = frozenset({
    "(",
    "[",
    "{",
    ",",
    ";",
    ":",
    "?",
    "=",
    "!",
    "&",
    "|",
    "~",
    "^",
    "+",
    "-",
    "*",
    "/",
    "%",
    "<",
    ">",
    "=>",
    "==",
    "===",
    "!=",
    "!==",
    "&&",
    "||",
    "??",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "**=",
    "??=",
    "&&=",
    "||=",
    "<<=",
    ">>=",
    ">>>=",
    "&=",
    "|=",
    "^=",
    "<=",
    ">=",
    "**",
    "<<",
    ">>",
    ">>>",
    "...",
})
_JS_OBJ_LITERAL_PREV_TOKENS: frozenset[str] = frozenset({
    "(",
    "[",
    ",",
    ":",
    "?",
    "=",
    "!",
    "&",
    "|",
    "~",
    "^",
    "+",
    "-",
    "*",
    "/",
    "%",
    "<",
    ">",
    "=>",
    "==",
    "===",
    "!=",
    "!==",
    "&&",
    "||",
    "??",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "**=",
    "??=",
    "&&=",
    "||=",
    "<<=",
    ">>=",
    ">>>=",
    "&=",
    "|=",
    "^=",
    "<=",
    ">=",
    "**",
    "<<",
    ">>",
    ">>>",
    "...",
    "return",
    "throw",
    "yield",
    "await",
    "case",
    "typeof",
    "void",
    "delete",
    "in",
    "instanceof",
    "new",
    "of",
    "default",
})
_JS_CTRL_PAREN_HEADS: frozenset[str] = frozenset({"if", "while", "for", "with"})
_JS_LINE_TERMS = "\n\r\u2028\u2029"
_JS_HORIZ_WS = " \t\v\f\u00a0\ufeff"


def _is_js_horiz_ws(ch: str) -> bool:
    if ch in _JS_HORIZ_WS:
        return True
    return ord(ch) > 0xA0 and unicodedata.category(ch) == "Zs"


def _is_js_ws(ch: str) -> bool:
    return ch in _JS_LINE_TERMS or _is_js_horiz_ws(ch)


class _JsLexTracker:
    """Tracks JS paren/brace context to distinguish division vs regex literals and line starts."""

    def __init__(self, *, at_line_start: bool = True) -> None:
        self.last_tok: str | None = None
        self.prev_tok: str | None = None
        self.delim_stack: list[tuple[str, bool]] = []
        self.at_line_start = at_line_start

    def record(self, tok: str) -> None:
        self.prev_tok = self.last_tok
        self.last_tok = tok
        self.at_line_start = False

    def newline(self) -> None:
        self.at_line_start = True

    def can_be_regex(self) -> bool:
        return (
            self.last_tok is None
            or self.last_tok in _JS_REGEX_PREV_TOKENS
            or self.last_tok in _JS_REGEX_PREV_KEYWORDS
            or self.last_tok in {"_CTRL_CLOSE_PAREN_", "_BLOCK_CLOSE_BRACE_"}
        )

    def open_paren(self) -> None:
        is_ctrl = (
            self.last_tok in _JS_CTRL_PAREN_HEADS
            or (self.last_tok == "await" and self.prev_tok == "for")
        )
        self.delim_stack.append(("(", is_ctrl))
        self.record("(")

    def close_paren(self) -> None:
        is_ctrl = False
        if self.delim_stack and self.delim_stack[-1][0] == "(":
            _, is_ctrl = self.delim_stack.pop()
        self.record("_CTRL_CLOSE_PAREN_" if is_ctrl else ")")

    def open_bracket(self) -> None:
        self.delim_stack.append(("[", False))
        self.record("[")

    def close_bracket(self) -> None:
        if self.delim_stack and self.delim_stack[-1][0] == "[":
            self.delim_stack.pop()
        self.record("]")

    def open_brace(self) -> None:
        is_block = self.last_tok not in _JS_OBJ_LITERAL_PREV_TOKENS
        self.delim_stack.append(("{", is_block))
        self.record("{")

    def close_brace(self) -> None:
        is_block = True
        if self.delim_stack and self.delim_stack[-1][0] == "{":
            _, is_block = self.delim_stack.pop()
        self.record("_BLOCK_CLOSE_BRACE_" if is_block else "}")


def _skip_js_regex_literal(src: str, start: int) -> tuple[int, bool]:
    """Advance past a JS /.../flags regex literal starting at `start`."""
    n = len(src)
    i = start + 1
    in_class = False
    while i < n:
        rc = src[i]
        if rc == "\\":
            if i + 1 < n and src[i + 1] in _JS_LINE_TERMS:
                return i + 1, False
            i += 2
            continue
        if rc == "[":
            in_class = True
        elif rc == "]" and in_class:
            in_class = False
        elif rc == "/" and not in_class:
            i += 1
            while i < n and src[i].isalpha():
                i += 1
            return i, True
        elif rc in _JS_LINE_TERMS:
            return i, False
        i += 1
    return n, False


def _find_js_template_expr_end(src: str, start: int) -> tuple[int, bool]:
    """Find the closing `}` of a `${...}` template expression starting after `${`."""
    n = len(src)
    i = start
    brace_depth = 1
    lex = _JsLexTracker(at_line_start=False)
    while i < n:
        ch = src[i]
        if ch in _JS_LINE_TERMS:
            lex.newline()
            i += 1
            continue
        if _is_js_horiz_ws(ch):
            i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] not in _JS_LINE_TERMS:
                i += 1
            continue
        if (ch == "<" and src.startswith("<!--", i)) or (
            lex.at_line_start and ch == "-" and src.startswith("-->", i)
        ):
            i += 4 if ch == "<" else 3
            while i < n and src[i] not in _JS_LINE_TERMS:
                i += 1
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            saw_nl = False
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                if src[i] in _JS_LINE_TERMS:
                    saw_nl = True
                i += 1
            i = i + 2 if i + 1 < n else n
            if saw_nl:
                lex.newline()
            continue
        if ch in ("'", '"'):
            q = ch
            i += 1
            while i < n:
                c = src[i]
                if c == "\\":
                    if i + 2 < n and src[i + 1] == "\r" and src[i + 2] == "\n":
                        i += 3
                    else:
                        i += 2
                    continue
                if c == q:
                    i += 1
                    break
                if c in _JS_LINE_TERMS:
                    break
                i += 1
            lex.record("_STR_")
            continue
        if ch == "`":
            i += 1
            while i < n:
                c = src[i]
                if c == "\\":
                    if i + 2 < n and src[i + 1] == "\r" and src[i + 2] == "\n":
                        i += 3
                    else:
                        i += 2
                    continue
                if c == "`":
                    i += 1
                    break
                if c == "$" and i + 1 < n and src[i + 1] == "{":
                    sub_end, terminated = _find_js_template_expr_end(src, i + 2)
                    i = sub_end + 1 if terminated else n
                    continue
                i += 1
            lex.record("_STR_")
            continue
        if ch == "/" and lex.can_be_regex():
            i, _ = _skip_js_regex_literal(src, i)
            lex.record("_REG_")
            continue
        if ch == "(":
            lex.open_paren()
            i += 1
            continue
        if ch == ")":
            lex.close_paren()
            i += 1
            continue
        if ch == "[":
            lex.open_bracket()
            i += 1
            continue
        if ch == "]":
            lex.close_bracket()
            i += 1
            continue
        if ch == "{":
            brace_depth += 1
            lex.open_brace()
            i += 1
            continue
        if ch == "}":
            brace_depth -= 1
            if brace_depth == 0:
                return i, True
            lex.close_brace()
            i += 1
            continue
        if ch.isalpha() or ch in ("_", "$"):
            s = i
            while i < n and (src[i].isalnum() or src[i] in ("_", "$")):
                i += 1
            lex.record(src[s:i])
            continue
        if ch.isdigit():
            s = i
            while i < n and (src[i].isalnum() or src[i] in (".", "_")):
                i += 1
            lex.record("_NUM_")
            continue
        matched_op = None
        for op in _JS_MULTI_OPS:
            if src.startswith(op, i):
                matched_op = op
                break
        if matched_op is not None:
            lex.record(matched_op)
            i += len(matched_op)
            continue
        lex.record(ch)
        i += 1
    return n, False


def _check_balanced_js(js: str, *, _at_line_start: bool = True) -> str | None:
    """Lightweight lexical check for unbalanced quotes, regexes, templates, or (), {}, [] in view JS."""
    stack: list[str] = []
    pairs = {")": "(", "}": "{", "]": "["}
    lex = _JsLexTracker(at_line_start=_at_line_start)
    i = 0
    n = len(js)
    while i < n:
        ch = js[i]
        if ch in _JS_LINE_TERMS:
            lex.newline()
            i += 1
            continue
        if _is_js_horiz_ws(ch):
            i += 1
            continue
        # Line comment
        if ch == "/" and i + 1 < n and js[i + 1] == "/":
            i += 2
            while i < n and js[i] not in _JS_LINE_TERMS:
                i += 1
            continue
        # Annex B HTML-like single-line comment
        if (ch == "<" and js.startswith("<!--", i)) or (
            lex.at_line_start and ch == "-" and js.startswith("-->", i)
        ):
            i += 4 if ch == "<" else 3
            while i < n and js[i] not in _JS_LINE_TERMS:
                i += 1
            continue
        # Block comment
        if ch == "/" and i + 1 < n and js[i + 1] == "*":
            i += 2
            saw_nl = False
            while i + 1 < n and not (js[i] == "*" and js[i + 1] == "/"):
                if js[i] in _JS_LINE_TERMS:
                    saw_nl = True
                i += 1
            if i + 1 >= n:
                return "Unterminated block comment /* ... */ in view JS"
            i += 2
            if saw_nl:
                lex.newline()
            continue
        # Quoted string
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                c = js[i]
                if c == "\\":
                    if i + 2 < n and js[i + 1] == "\r" and js[i + 2] == "\n":
                        i += 3
                    else:
                        i += 2
                    continue
                if c == quote:
                    i += 1
                    break
                if c in _JS_LINE_TERMS:
                    return f"Unterminated {quote} string literal in view JS"
                i += 1
            else:
                return f"Unterminated {quote} string literal in view JS"
            lex.record("_STR_")
            continue
        # Template literal (with recursive ${...} balance verification)
        if ch == "`":
            i += 1
            while i < n:
                c = js[i]
                if c == "\\":
                    if i + 2 < n and js[i + 1] == "\r" and js[i + 2] == "\n":
                        i += 3
                    else:
                        i += 2
                    continue
                if c == "`":
                    i += 1
                    break
                if c == "$" and i + 1 < n and js[i + 1] == "{":
                    expr_start = i + 2
                    expr_end, terminated = _find_js_template_expr_end(js, expr_start)
                    if not terminated:
                        return "Unterminated template expression ${...} in view JS"
                    sub_err = _check_balanced_js(js[expr_start:expr_end], _at_line_start=False)
                    if sub_err:
                        return sub_err
                    i = expr_end + 1
                    continue
                i += 1
            else:
                return "Unterminated ` string literal in view JS"
            lex.record("_STR_")
            continue
        # Regex literal
        if ch == "/" and lex.can_be_regex():
            i, reg_ok = _skip_js_regex_literal(js, i)
            if not reg_ok:
                return "Unterminated /.../ regex literal in view JS"
            lex.record("_REG_")
            continue
        if ch in "({[":
            stack.append(ch)
            if ch == "(":
                lex.open_paren()
            elif ch == "[":
                lex.open_bracket()
            else:
                lex.open_brace()
            i += 1
            continue
        if ch in ")}]":
            if not stack or stack[-1] != pairs[ch]:
                return f"Unmatched '{ch}' in view JS"
            stack.pop()
            if ch == ")":
                lex.close_paren()
            elif ch == "]":
                lex.close_bracket()
            else:
                lex.close_brace()
            i += 1
            continue
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            while i < n and (js[i].isalnum() or js[i] in ("_", "$")):
                i += 1
            lex.record(js[start:i])
            continue
        if ch.isdigit():
            start = i
            while i < n and (js[i].isalnum() or js[i] in (".", "_")):
                i += 1
            lex.record("_NUM_")
            continue
        matched_op = None
        for op in _JS_MULTI_OPS:
            if js.startswith(op, i):
                matched_op = op
                break
        if matched_op is not None:
            lex.record(matched_op)
            i += len(matched_op)
            continue
        lex.record(ch)
        i += 1
    if stack:
        return f"Unclosed '{stack[-1]}' in view JS"
    return None


def _lint_html_js(
    *,
    view_id: str,
    label: str,
    html: str,
    js: str,
    findings: list[dict[str, str]],
) -> None:
    if _INLINE_HANDLER_RE.search(html):
        findings.append({
            "view_id": view_id,
            "severity": "warning",
            "code": "inline_event_handler",
            "message": f"{label} HTML contains an inline on*= attribute blocked by strict CSP.",
            "hint": "Attach handlers via addEventListener in view.js or use window.forkops.ui helpers.",
        })
    if js.strip():
        syntax_err = _check_balanced_js(js)
        if syntax_err:
            findings.append({
                "view_id": view_id,
                "severity": "error",
                "code": "js_syntax_balance",
                "message": f"{label}: {syntax_err}.",
                "hint": "Check for truncated code, missing closing braces, or unterminated string literals.",
            })
        if _DISALLOWED_NET_RE.search(js):
            findings.append({
                "view_id": view_id,
                "severity": "warning",
                "code": "network_call_blocked",
                "message": f"{label} JS calls a network API blocked by connect-src 'none'.",
                "hint": "Declare SQL queries in spec.queries and consume results via window.forkops.onData(d).",
            })


def lint_views(views: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Run fast static checks on custom view and custom_sandbox/editorial_html block HTML/JS."""
    findings: list[dict[str, str]] = []
    for view in views:
        vid = str(view.get("id") or "view")
        vmode = view_mode(view)
        if vmode == "blocks":
            for blk in view.get("blocks") or []:
                if not isinstance(blk, Mapping):
                    continue
                bkind = blk.get("kind")
                if bkind == "custom_sandbox":
                    bid = str(blk.get("id") or "block")
                    _lint_html_js(
                        view_id=vid,
                        label=f"View '{vid}' block '{bid}'",
                        html=str(blk.get("html") or ""),
                        js=str(blk.get("js") or ""),
                        findings=findings,
                    )
                elif bkind == "editorial_html":
                    bid = str(blk.get("id") or "block")
                    _lint_html_js(
                        view_id=vid,
                        label=f"View '{vid}' editorial_html block '{bid}'",
                        html=str(blk.get("html") or ""),
                        js="",
                        findings=findings,
                    )
        elif vmode == "editorial":
            _lint_html_js(
                view_id=vid,
                label=f"Editorial view '{vid}'",
                html=str(view.get("html") or ""),
                js="",
                findings=findings,
            )
        else:
            _lint_html_js(
                view_id=vid,
                label=f"View '{vid}'",
                html=str(view.get("html") or ""),
                js=str(view.get("js") or ""),
                findings=findings,
            )
    return findings


def params_to_json_schema(
    params: Sequence[Mapping[str, Any]],
    *,
    views: Sequence[Mapping[str, Any]] | None = None,
    queries: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert Package v2 params into a standard JSON Schema for self-describing agent discovery."""
    type_map = {
        "string": {"type": "string"},
        "number": {"type": "number"},
        "boolean": {"type": "boolean"},
        "date": {"type": "string", "format": "date", "description": "ISO date YYYY-MM-DD"},
        "period": {"type": "string", "description": "Fiscal period such as FY27 Q4 or FY27 Nov"},
    }
    inferred = (
        infer_param_views({"params": list(params), "views": list(views), "queries": dict(queries or {})})
        if views is not None
        else {}
    )
    properties: dict[str, Any] = {}
    for p in params:
        pname = str(p["name"])
        prop = dict(type_map.get(str(p.get("type")), {"type": "string"}))
        prop["title"] = str(p.get("label") or pname)
        if p.get("default") is not None:
            prop["default"] = deepcopy(p["default"])
        if p.get("options_query"):
            prop["x-options-query"] = p["options_query"]
        if p.get("scope") is not None:
            prop["x-scope"] = p["scope"]
        if p.get("views") is not None:
            prop["x-views"] = list(p["views"])
        elif param_scope(p) == "view" and inferred.get(pname):
            prop["x-views"] = list(inferred[pname])
        properties[pname] = prop
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }


def materialize_default_pulse_view(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Materialize the default Sales Analytics Overview tab into a composable mode='blocks' view.

    Honors any existing `base_views` visibility rules (story, kpi_strip, hidden_kpis,
    attention_strip, enabled, hidden) so surgical edits (`upsert_block`, `remove_block`,
    `upsert_dataset`) on `view_id='sales_analytics'` preserve the owner's current layout.
    """
    bv = spec.get("base_views") if isinstance(spec.get("base_views"), Mapping) else {}
    blocks: list[dict[str, Any]] = []
    if bv.get("story") is not False:
        blocks.append({
            "id": "story",
            "kind": "native_story",
            "span": 12,
            "show_signals": bv.get("attention_strip") is not False,
            "show_recommendations": True,
        })
    hidden_kpis = _effective_hidden_kpis(bv)
    if bv.get("kpi_strip") is not False and len(hidden_kpis) < len(BASE_KPI_IDS):
        kpi_blk: dict[str, Any] = {
            "id": "kpis",
            "kind": "native_kpi_strip",
            "span": 12,
        }
        if hidden_kpis:
            kpi_blk["hidden_kpis"] = [k for k in BASE_KPI_IDS if k in hidden_kpis]
        blocks.append(kpi_blk)
    for metric_id in effective_base_sections(bv):
        blocks.append({
            "id": metric_id,
            "kind": "native_card",
            "metric": metric_id,
            "span": 12,
        })
    if not blocks:
        blocks.append({"id": "story", "kind": "native_story", "span": 12, "show_signals": True, "show_recommendations": True})
    return {
        "id": "sales_analytics",
        "title": "Sales Analytics",
        "mode": "blocks",
        "blocks": blocks,
    }


FLIP_LOOK_TYPES: frozenset[str] = frozenset({
    "bar",
    "line",
    "area",
    "funnel",
    "heatmap",
    "waterfall",
    "table",
    "kpi_strip",
    "callout",
    "us_map",
    "geo_map",
    "scatter",
    "combo",
    "distribution",
    "dumbbell",
})
_NUMERIC_COL_TYPE_SET: frozenset[str] = frozenset({
    "integer",
    "bigint",
    "numeric",
    "double precision",
    "real",
    "smallint",
    "number",
})
_LINEAGE_SKIP_COLS: frozenset[str] = frozenset({"deal_ids", "hubspot_id", "deal_id", "deal_hubspot_id"})
_GEO_HINT_RE = re.compile(r"^(?:state|state_code|company_state_code|region|country|country_code|company_country_code|territory|geo)$", re.IGNORECASE)
_TIME_HINT_RE = re.compile(r"^(?:day|date|week|month|quarter|fiscal_quarter|fiscal_month|period|year|closedate|createdate)$", re.IGNORECASE)
_COUNT_HINT_RE = re.compile(r"^(?:count|deal_count|won_count|closed_count|open_count|cnt)$", re.IGNORECASE)
_SQL_ALIAS_RE = re.compile(r"\bAS\s+([a-zA-Z_][a-zA-Z0-9_]*)\b", re.IGNORECASE)
_FLIP_OP_META_KEYS: frozenset[str] = frozenset({"op", "view_id", "block_id", "id", "type", "kind", "target_kind", "overrides"})


def _clean_col_label(col_name: str) -> str:
    return col_name.replace("_", " ").strip().title() or col_name


def _deep_merge_dict(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    out = deepcopy(dict(base))
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            nested = _deep_merge_dict(out[k], v)
            if nested:
                out[k] = nested
            else:
                out.pop(k, None)
        else:
            out[k] = deepcopy(v)
    return out


def _merge_block_patch(old_blk: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a partial shallow/nested merge onto an existing block; None deletes optional fields."""
    merged = deepcopy(dict(old_blk))
    bkind = str(merged.get("kind") or "")
    allowed_k = BLOCK_KIND_FIELDS.get(bkind, frozenset())

    for k, v in patch.items():
        if k == "top_n" and bkind in {"bar", "table"}:
            if v is None:
                merged.pop("limit", None)
            else:
                merged["limit"] = _coerce_int_str(v)
            continue
        if k == "stacked" and bkind == "bar":
            if v is None:
                merged.pop("stack", None)
            else:
                merged["stack"] = _coerce_bool_str(v)
            continue
        if k == "value_format":
            if v is None:
                merged.pop("format", None)
                merged.pop("number_format", None)
            elif isinstance(v, str) and v in KPI_FORMATS and "format" in allowed_k:
                merged["format"] = v
            elif isinstance(v, str) and v in NUMBER_FORMATS and "number_format" in allowed_k:
                merged["number_format"] = v
            elif "format" in allowed_k:
                merged["format"] = v
            else:
                merged["number_format"] = v
            continue
        if k == "palette":
            if v is None:
                merged.pop("palette", None)
                if bkind in {"geo_map", "heatmap"}:
                    merged.pop("color_scale", None)
            elif bkind in {"geo_map", "heatmap"} and isinstance(v, str) and v in COLOR_SCALE_VALUES:
                merged["color_scale"] = v
                merged.pop("palette", None)
            elif bkind in COLOR_MAP_BLOCK_KINDS and isinstance(v, Mapping):
                existing_cm = merged.get("color_map")
                if isinstance(existing_cm, Mapping):
                    nested_cm = _deep_merge_dict(existing_cm, v)
                    if nested_cm:
                        merged["color_map"] = nested_cm
                    else:
                        merged.pop("color_map", None)
                else:
                    merged["color_map"] = deepcopy(dict(v))
                merged.pop("palette", None)
            else:
                merged["palette"] = deepcopy(v)
            continue

        if k in {"title", "subtitle"} and isinstance(v, str) and not v.strip():
            merged.pop(k, None)
            continue

        if v is None:
            merged.pop(k, None)
        elif isinstance(v, Mapping) and isinstance(merged.get(k), Mapping):
            nested = _deep_merge_dict(merged[k], v)
            if nested:
                merged[k] = nested
            else:
                merged.pop(k, None)
        else:
            merged[k] = deepcopy(v)

    return _coerce_block_input(merged)


def _map_flip_override_aliases(eff_kind: str, raw_overrides: Mapping[str, Any]) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for k, v in raw_overrides.items():
        if k == "value":
            if eff_kind in {"geo_map", "funnel", "waterfall", "heatmap", "distribution"}:
                mapped.setdefault("value_col", v)
            elif eff_kind in {"bar", "line", "area", "scatter"}:
                mapped.setdefault("y", v)
            elif eff_kind == "combo":
                mapped.setdefault("bar_y", v)
            elif eff_kind == "dumbbell":
                mapped.setdefault("end_col", v)
            else:
                mapped[k] = v
        elif k == "label":
            if eff_kind in {"bar", "line", "area", "combo"}:
                mapped.setdefault("x", v)
            elif eff_kind == "funnel":
                mapped.setdefault("stage_col", v)
            elif eff_kind == "waterfall":
                mapped.setdefault("step_col", v)
            elif eff_kind == "dumbbell":
                mapped.setdefault("category_col", v)
            elif eff_kind == "geo_map":
                mapped.setdefault("region_col", v)
            elif eff_kind in {"scatter", "distribution"}:
                mapped.setdefault("label_col", v)
            else:
                mapped[k] = v
        elif k == "stage" and eff_kind == "funnel":
            mapped.setdefault("stage_col", v)
        elif k == "state" and eff_kind == "geo_map":
            mapped.setdefault("region_col", v)
        elif k == "step" and eff_kind == "waterfall":
            mapped.setdefault("step_col", v)
        else:
            mapped[k] = v
    return mapped


def _infer_flip_columns(
    old_blk: Mapping[str, Any],
    *,
    view_datasets: Mapping[str, Any],
    pkg_queries: Mapping[str, Any],
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Return ordered `(col_name, kind_hint)` pairs (`dim`|`num`|`geo`|`type`) and col_types map."""
    ds_name = old_blk.get("dataset")
    cols: list[tuple[str, str]] = []
    col_types: dict[str, str] = {}
    seen: set[str] = set()

    def _add(name: Any, hint: str, pg_type: str = "text") -> None:
        if not isinstance(name, str):
            return
        c = name.strip()
        if not c or c.startswith("$control.") or c in _LINEAGE_SKIP_COLS or c in seen:
            return
        seen.add(c)
        cols.append((c, hint))
        col_types[c] = pg_type

    if isinstance(ds_name, str) and ds_name in BASE_DATASET_SCHEMAS:
        schema = BASE_DATASET_SCHEMAS[ds_name]
        ct = schema.get("col_types") or {}
        for cname in schema.get("columns") or ():
            pg_t = str(ct.get(cname, "text"))
            if pg_t.endswith("[]") or cname in _LINEAGE_SKIP_COLS:
                continue
            if pg_t in _NUMERIC_COL_TYPE_SET:
                _add(cname, "num", pg_t)
            elif _GEO_HINT_RE.fullmatch(cname):
                _add(cname, "geo", pg_t)
            else:
                _add(cname, "dim", pg_t)
        return cols, col_types

    # Infer from existing block bindings
    for dk in ("x", "stage_col", "step_col", "category_col", "region_col", "series", "group_col", "label_col", "color_col"):
        val = old_blk.get(dk)
        if isinstance(val, str):
            hint = "geo" if (dk == "region_col" or _GEO_HINT_RE.fullmatch(val.strip())) else "dim"
            _add(val, hint, "text")
    for mk in ("y", "value_col", "bar_y", "line_y", "benchmark_col", "target_col", "end_col", "start_col", "size_col", "count_col", "days_col"):
        val = old_blk.get(mk)
        if isinstance(val, str):
            _add(val, "num", "numeric")
    if isinstance(old_blk.get("type_col"), str):
        _add(old_blk["type_col"], "type", "text")
    for col_obj in old_blk.get("columns") or ():
        if isinstance(col_obj, Mapping) and isinstance(col_obj.get("field"), str):
            fmt = str(col_obj.get("format") or "")
            is_num = fmt in KPI_FORMATS - {"text"} or fmt == "bar"
            _add(col_obj["field"], "num" if is_num else "dim", "numeric" if is_num else "text")
    for item_obj in old_blk.get("items") or ():
        if isinstance(item_obj, Mapping) and isinstance(item_obj.get("field"), str):
            _add(item_obj["field"], "num", "numeric")
    for tcol in old_blk.get("tooltip_cols") or ():
        if isinstance(tcol, str):
            _add(tcol, "num" if _COUNT_HINT_RE.fullmatch(tcol.strip()) else "dim", "integer" if _COUNT_HINT_RE.fullmatch(tcol.strip()) else "text")

    # Light fallback: inspect SELECT ... AS aliases from SQL if block lacked explicit bindings
    if isinstance(ds_name, str):
        ds_def = view_datasets.get(ds_name) or pkg_queries.get(ds_name)
        sql_txt = ds_def.get("sql") if isinstance(ds_def, Mapping) else None
        if isinstance(sql_txt, str):
            for alias in _SQL_ALIAS_RE.findall(sql_txt):
                if alias not in _LINEAGE_SKIP_COLS:
                    _add(alias, "num" if re.search(r"(?:amount|rev|total|count|cnt|pct|rate|days|avg|sum|val)", alias, re.I) else "dim")

    return cols, col_types


def _flip_block_look(
    old_blk: Mapping[str, Any],
    target_type: str,
    raw_overrides: Mapping[str, Any],
    *,
    view_datasets: Mapping[str, Any],
    pkg_queries: Mapping[str, Any],
) -> dict[str, Any]:
    """Convert an existing block (including native_card) to another visual type in 1 op."""
    eff_kind = "geo_map" if target_type == "us_map" else target_type
    mapped_overrides = _map_flip_override_aliases(eff_kind, raw_overrides)
    if target_type == "us_map":
        mapped_overrides.setdefault("map", "us_states")

    # Auto-promote native_card first via canonical base:* promotion logic.
    if old_blk.get("kind") == "native_card":
        metric = old_blk.get("metric")
        if not metric and isinstance(old_blk.get("card"), str) and old_blk["card"].startswith("sales_analytics:"):
            metric = old_blk["card"].split(":", 1)[1]
        if isinstance(metric, str) and metric in _KIND_PROMOTION_PRESETS:
            ds_id = f"base:{metric}"
            def_kind = str(BASE_DATASET_SCHEMAS[ds_id]["default_promotion"]["kind"])
            if eff_kind == "table" or eff_kind in _KIND_PROMOTION_PRESETS[metric] or eff_kind == def_kind:
                promoted = promote_native_card_block(old_blk, target_kind=eff_kind, overrides=mapped_overrides)
                if eff_kind == "bar" and promoted.get("variant") in {"horizontal", "ranked", "bullet"} and "orientation" not in mapped_overrides:
                    promoted["orientation"] = "horizontal"
                    if promoted.get("variant") == "ranked" and "sort" not in mapped_overrides:
                        promoted["sort"] = "value_desc"
                return _coerce_block_input(promoted)
        # Promote to default Tier-1 block on base:<metric>, then smart-map to target eff_kind.
        old_blk = promote_native_card_block(old_blk)

    cols, col_types = _infer_flip_columns(old_blk, view_datasets=view_datasets, pkg_queries=pkg_queries)
    dim_cols = [c for c, h in cols if h in {"dim", "geo"}]
    num_cols = [c for c, h in cols if h == "num" and c not in {"day", "days_remaining", "stage_order", "display_order"}]
    all_num_cols = [c for c, h in cols if h == "num"]
    geo_cols = [c for c, h in cols if h == "geo" or _GEO_HINT_RE.fullmatch(c)]

    # Extract current semantic dimension & measure, respecting horizontal bar conventions.
    old_x = old_blk.get("x")
    old_y = old_blk.get("y")
    if old_blk.get("kind") == "bar" and isinstance(old_x, str) and isinstance(old_y, str):
        if col_types.get(old_x) in _NUMERIC_COL_TYPE_SET and col_types.get(old_y) not in _NUMERIC_COL_TYPE_SET:
            old_x, old_y = old_y, old_x

    dim = (
        old_x
        or old_blk.get("stage_col")
        or old_blk.get("step_col")
        or old_blk.get("category_col")
        or old_blk.get("region_col")
        or old_blk.get("group_col")
        or old_blk.get("label_col")
        or (dim_cols[0] if dim_cols else (cols[0][0] if cols else None))
    )
    measure = (
        old_y
        or old_blk.get("value_col")
        or old_blk.get("bar_y")
        or old_blk.get("end_col")
        or (num_cols[0] if num_cols else (all_num_cols[0] if all_num_cols else None))
    )
    measure2 = (
        old_blk.get("line_y")
        or old_blk.get("benchmark_col")
        or old_blk.get("target_col")
        or old_blk.get("start_col")
        or next((c for c in num_cols if c != measure), None)
        or next((c for c in all_num_cols if c != measure and c != dim), None)
    )
    series_dim = (
        old_blk.get("series")
        or old_blk.get("group_col")
        or next((c for c in dim_cols if c != dim), None)
    )

    out: dict[str, Any] = {
        k: deepcopy(v) for k, v in old_blk.items() if k in COMMON_BLOCK_FIELDS and k != "kind"
    }
    out["kind"] = eff_kind
    if old_blk.get("format") is not None and eff_kind in FORMATTABLE_BLOCK_KINDS:
        out["format"] = old_blk["format"]
    if old_blk.get("number_format") is not None and eff_kind in NUMBER_FORMAT_BLOCK_KINDS:
        out["number_format"] = old_blk["number_format"]
    if old_blk.get("decimals") is not None and eff_kind in DECIMALS_BLOCK_KINDS:
        out["decimals"] = old_blk["decimals"]
    if old_blk.get("show_values") is not None and eff_kind in SHOW_VALUES_BLOCK_KINDS:
        out["show_values"] = old_blk["show_values"]
    if old_blk.get("display") is not None and eff_kind in DISPLAYABLE_BLOCK_KINDS:
        out["display"] = old_blk["display"]
    if old_blk.get("tooltip_cols") is not None and eff_kind in TOOLTIP_COLS_BLOCK_KINDS:
        out["tooltip_cols"] = deepcopy(old_blk["tooltip_cols"])
    if old_blk.get("color_map") is not None and eff_kind in COLOR_MAP_BLOCK_KINDS:
        out["color_map"] = deepcopy(old_blk["color_map"])
    if old_blk.get("sort") is not None:
        old_sort = old_blk["sort"]
        if eff_kind == "dumbbell" and isinstance(old_sort, str) and old_sort in DUMBBELL_SORTS:
            out["sort"] = old_sort
        elif eff_kind in SORTABLE_CHART_KINDS and isinstance(old_sort, str) and old_sort in CHART_SORTS:
            out["sort"] = old_sort
        elif eff_kind == "table" and (
            (isinstance(old_sort, str) and old_sort in CHART_SORTS) or isinstance(old_sort, Mapping)
        ):
            out["sort"] = deepcopy(old_sort)

    if eff_kind == "bar":
        if dim:
            out["x"] = dim
        if measure:
            out["y"] = measure
        if old_blk.get("orientation"):
            out["orientation"] = old_blk["orientation"]
        elif isinstance(dim, str) and _TIME_HINT_RE.fullmatch(dim):
            out["orientation"] = "vertical"
        else:
            out["orientation"] = "horizontal"
        for carry in ("series", "stack", "limit", "target", "target_col", "x_label", "y_label"):
            if old_blk.get(carry) is not None:
                out[carry] = deepcopy(old_blk[carry])
    elif eff_kind in {"line", "area"}:
        if dim:
            out["x"] = dim
        if measure:
            out["y"] = measure
        for carry in ("series", "benchmark_col", "reference_line", "x_label", "y_label"):
            if old_blk.get(carry) is not None:
                out[carry] = deepcopy(old_blk[carry])
    elif eff_kind == "funnel":
        if dim:
            out["stage_col"] = dim
        if measure:
            out["value_col"] = measure
        cnt_col = old_blk.get("count_col") or next((c for c, _ in cols if _COUNT_HINT_RE.fullmatch(c) and c != measure), None)
        if cnt_col:
            out["count_col"] = cnt_col
        if old_blk.get("order_col"):
            out["order_col"] = old_blk["order_col"]
    elif eff_kind == "heatmap":
        out["x"] = series_dim or dim or "x"
        out["y"] = dim if (dim and dim != out["x"]) else (series_dim or dim or "y")
        if measure:
            out["value_col"] = measure
        if old_blk.get("count_col"):
            out["count_col"] = old_blk["count_col"]
        if old_blk.get("color_scale"):
            out["color_scale"] = old_blk["color_scale"]
    elif eff_kind == "waterfall":
        if dim:
            out["step_col"] = dim
        if measure:
            out["value_col"] = measure
        t_col = old_blk.get("type_col") or next((c for c, _ in cols if c in {"waterfall_type", "step_type"}), None)
        if t_col:
            out["type_col"] = t_col
    elif eff_kind == "geo_map":
        out["map"] = old_blk.get("map") or "us_states"
        region_c = old_blk.get("region_col") or (geo_cols[0] if geo_cols else dim)
        if region_c:
            out["region_col"] = region_c
        if measure:
            out["value_col"] = measure
        out["color_scale"] = old_blk.get("color_scale") or "good"
    elif eff_kind == "combo":
        if dim:
            out["x"] = dim
        if measure:
            out["bar_y"] = measure
        if measure2 or measure:
            out["line_y"] = measure2 or measure
    elif eff_kind == "scatter":
        if measure:
            out["x"] = measure
        if measure2 or measure:
            out["y"] = measure2 or measure
        if dim and dim not in {out.get("x"), out.get("y")}:
            out["label_col"] = dim
    elif eff_kind == "distribution":
        if measure:
            out["value_col"] = measure
        if series_dim:
            out["group_col"] = series_dim
    elif eff_kind == "dumbbell":
        if dim:
            out["category_col"] = dim
        if measure2 or measure:
            out["start_col"] = measure2 or measure
        if measure:
            out["end_col"] = measure
    elif eff_kind == "table":
        ds_id = out.get("dataset")
        if old_blk.get("kind") == "table" and isinstance(old_blk.get("columns"), list) and old_blk["columns"]:
            out["columns"] = deepcopy(old_blk["columns"])
        elif isinstance(ds_id, str) and ds_id.startswith("base:") and ds_id.split(":", 1)[1] in _TABLE_PROMOTION_COLUMNS:
            out["columns"] = deepcopy(_TABLE_PROMOTION_COLUMNS[ds_id.split(":", 1)[1]])
        else:
            tbl_cols: list[dict[str, Any]] = []
            added_f: set[str] = set()
            ordered_candidates: list[tuple[str, bool, str | None]] = []
            if isinstance(dim, str):
                ordered_candidates.append((dim, False, None))
            if isinstance(series_dim, str):
                ordered_candidates.append((series_dim, False, None))
            if isinstance(measure, str):
                ordered_candidates.append((measure, True, old_blk.get("format")))
            if isinstance(measure2, str):
                ordered_candidates.append((measure2, True, None))
            for cname, chint in cols:
                ordered_candidates.append((cname, chint == "num", None))
            for cname, is_num, cfmt in ordered_candidates:
                if cname in added_f or cname in _LINEAGE_SKIP_COLS:
                    continue
                added_f.add(cname)
                col_entry: dict[str, Any] = {"field": cname, "label": _clean_col_label(cname)}
                if isinstance(cfmt, str) and cfmt in TABLE_FORMATS:
                    col_entry["format"] = cfmt
                if is_num:
                    col_entry["align"] = "right"
                tbl_cols.append(col_entry)
                if len(tbl_cols) >= 8:
                    break
            if tbl_cols:
                out["columns"] = tbl_cols
    elif eff_kind == "kpi_strip":
        kpi_fields = [c for c in [measure, measure2, *num_cols] if isinstance(c, str)]
        seen_k: set[str] = set()
        items: list[dict[str, Any]] = []
        for idx_k, kf in enumerate(kpi_fields):
            if kf in seen_k:
                continue
            seen_k.add(kf)
            item: dict[str, Any] = {"label": _clean_col_label(kf), "field": kf}
            if idx_k == 0 and isinstance(old_blk.get("format"), str) and old_blk["format"] in KPI_FORMATS:
                item["format"] = old_blk["format"]
            items.append(item)
            if len(items) >= 4:
                break
        if items:
            out["items"] = items
    elif eff_kind == "callout":
        title_prefix = str(old_blk.get("title") or _clean_col_label(str(measure or old_blk.get("id") or "Summary")))
        fmt_val = old_blk.get("format") if isinstance(old_blk.get("format"), str) and old_blk["format"] in CALLOUT_FORMATS else None
        if isinstance(measure, str) and out.get("dataset"):
            tok = f"{{{{{measure}|{fmt_val}}}}}" if fmt_val else f"{{{{{measure}}}}}"
            out["template"] = f"{title_prefix}: {tok}"
        else:
            out["template"] = title_prefix
        out.setdefault("tone", "info")

    # Apply explicit overrides last (None deletes optional fields)
    if mapped_overrides:
        out = _merge_block_patch(out, mapped_overrides)
        out["kind"] = eff_kind
    if eff_kind == "bar" and out.get("variant") in {"horizontal", "ranked", "bullet"} and "orientation" not in mapped_overrides:
        out["orientation"] = "horizontal"
        if out.get("variant") == "ranked" and "sort" not in mapped_overrides and not out.get("sort"):
            out["sort"] = "value_desc"
    if eff_kind == "bar" and out.get("variant") in {"grouped", "horizontal", "vertical", "ranked", "bullet"} and "stack" not in mapped_overrides:
        out.pop("stack", None)

    return _coerce_block_input(out)


def build_spec_digest(
    spec: Mapping[str, Any] | None,
    *,
    package_name: str,
    active_version: str | None = None,
    has_draft: bool = False,
) -> dict[str, Any]:
    """Build a compact (~400-900 B) owner-only structural digest of a package spec.

    Contains ONLY structural metadata (package, active_version, has_draft,
    config_overrides if any, view/block IDs/types/spans/datasets/titles, and
    dataset IDs). Strictly omits raw SQL, view HTML/CSS/JS, and data rows.
    """
    is_official_rp = spec is None or (
        isinstance(spec, Mapping)
        and spec.get("extends") == "sales_analytics@v1"
    )
    raw_views: list[Mapping[str, Any]] = list(spec.get("views") or []) if isinstance(spec, Mapping) else []
    views_to_digest: list[Mapping[str, Any]] = []

    if spec is None:
        views_to_digest.append(materialize_default_pulse_view({"extends": "sales_analytics@v1", "views": []}))
    else:
        has_explicit_rp_tab = any(isinstance(v, Mapping) and v.get("id") == "sales_analytics" for v in raw_views)
        if is_official_rp and not has_explicit_rp_tab and effective_base_sections(spec.get("base_views")):
            views_to_digest.append(materialize_default_pulse_view(spec))
        views_to_digest.extend(v for v in raw_views if isinstance(v, Mapping))

    dataset_ids: list[str] = []
    seen_ds: set[str] = set()

    def _add_ds_id(ds_id: Any) -> None:
        if isinstance(ds_id, str) and ds_id and ds_id not in seen_ds:
            seen_ds.add(ds_id)
            dataset_ids.append(ds_id)

    if isinstance(spec, Mapping):
        for qname in sorted((spec.get("queries") or {}).keys()):
            _add_ds_id(qname)

    compact_views: list[dict[str, Any]] = []
    for v in views_to_digest:
        vid = str(v.get("id") or "")
        vtitle = str(v.get("title") or vid)
        v_mode = view_mode(v)
        for ds_name in sorted((v.get("datasets") or {}).keys()):
            _add_ds_id(ds_name)
        for qref in v.get("query_refs") or ():
            _add_ds_id(qref)
        if v_mode == "editorial":
            for ds_ref in extract_editorial_tag_refs(v.get("html"))["datasets"]:
                _add_ds_id(ds_ref)
        compact_blocks: list[dict[str, Any]] = []
        for blk in v.get("blocks") or ():
            if not isinstance(blk, Mapping) or not blk.get("id"):
                continue
            b_entry: dict[str, Any] = {
                "id": str(blk["id"]),
                "type": str(blk.get("kind") or ""),
                "span": int(blk["span"]) if isinstance(blk.get("span"), int) and not isinstance(blk.get("span"), bool) else 12,
            }
            ds_ref = blk.get("dataset")
            if isinstance(ds_ref, str) and ds_ref:
                b_entry["dataset"] = ds_ref
                _add_ds_id(ds_ref)
            for ds_item in blk.get("datasets") or ():
                _add_ds_id(ds_item)
            if blk.get("kind") == "editorial_html":
                for ed_ds in extract_editorial_tag_refs(blk.get("html"))["datasets"]:
                    _add_ds_id(ed_ds)
            b_title = blk.get("title")
            if isinstance(b_title, str) and b_title.strip():
                b_entry["title"] = b_title.strip()[:48]
            compact_blocks.append(b_entry)
        view_digest: dict[str, Any] = {
            "id": vid,
            "title": vtitle,
            "blocks": compact_blocks,
        }
        if v_mode == "editorial":
            view_digest["mode"] = "editorial"
        compact_views.append(view_digest)

    digest: dict[str, Any] = {
        "package": str(package_name),
        "active_version": str(active_version) if active_version is not None else None,
        "has_draft": bool(has_draft),
    }

    if isinstance(spec, Mapping) and isinstance(spec.get("config"), Mapping) and spec["config"]:
        if spec.get("extends") == "sales_analytics@v1":
            try:
                cfg_diff = diff_config_from_defaults(spec["config"])
            except Exception:
                cfg_diff = dict(spec["config"])
        else:
            cfg_diff = dict(spec["config"])
        if cfg_diff:
            digest["config_overrides"] = deepcopy(cfg_diff)

    digest["views"] = compact_views
    digest["datasets"] = dataset_ids
    return digest


def _ensure_patch_target_view(working: dict[str, Any], vid: str) -> dict[str, Any] | None:
    target = next((v for v in working["views"] if v["id"] == vid), None)
    if target is not None:
        return target
    if vid == "sales_analytics" and working.get("extends") == "sales_analytics@v1":
        mat = materialize_default_pulse_view(working)
        working["views"].insert(0, mat)
        return mat
    return None


def apply_patch_ops(
    spec: Mapping[str, Any],
    ops: Sequence[Mapping[str, Any]],
    *,
    sql_validator: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Apply surgical patch operations onto a validated Package v2 spec and re-validate."""
    if not isinstance(ops, list) or not (1 <= len(ops) <= MAX_PATCH_OPS):
        raise PackageError(f"ops must be a list of between 1 and {MAX_PATCH_OPS} patch operations")

    working = validate_spec(spec, sql_validator=sql_validator)
    working = deepcopy(working)

    for idx, op_item in enumerate(ops):
        if not isinstance(op_item, Mapping):
            raise PackageError(f"ops[{idx}] must be an object")
        op = op_item.get("op")
        if op == "set_metadata":
            op = "set_meta"
        if not isinstance(op, str) or op not in PATCH_OPS:
            raise PackageError(f"ops[{idx}].op {op!r} is unsupported; allowed: {', '.join(sorted(PATCH_OPS))}")

        if op == "set_meta":
            meta_payload: dict[str, Any] = {}
            if isinstance(op_item.get("metadata"), Mapping):
                meta_payload.update(op_item["metadata"])
            for k, v in op_item.items():
                if k not in {"op", "metadata"}:
                    meta_payload[k] = v
            unknown = sorted(set(meta_payload.keys()) - PATCH_SET_META_FIELDS)
            if unknown:
                raise PackageError(
                    f"ops[{idx}] set_meta has unknown field(s): {', '.join(unknown)}; "
                    f"allowed: {', '.join(sorted(PATCH_SET_META_FIELDS))}"
                )
            for key in PATCH_SET_META_FIELDS:
                if key in meta_payload:
                    working[key] = deepcopy(meta_payload[key])

        elif op == "set_config":
            cfg = op_item.get("config")
            replace = bool(op_item.get("replace", False))
            if cfg is None:
                working["config"] = None
            elif not isinstance(cfg, Mapping):
                raise PackageError(f"ops[{idx}] set_config requires 'config' to be an object or null")
            elif replace or working.get("config") is None:
                merged = deep_merge_config({}, cfg)
                working["config"] = merged or None
            else:
                merged = deep_merge_config(working["config"], cfg)
                working["config"] = merged or None

        elif op == "set_theme":
            theme_patch = op_item.get("theme")
            if theme_patch is None:
                working["theme"] = None
            elif not isinstance(theme_patch, Mapping):
                raise PackageError(f"ops[{idx}] set_theme requires 'theme' to be an object or null")
            else:
                unknown = sorted(set(theme_patch.keys()) - THEME_FIELD_SET)
                if unknown:
                    raise PackageError(
                        f"ops[{idx}] set_theme has unknown field(s): {', '.join(unknown)}; "
                        f"allowed: {', '.join(sorted(THEME_FIELD_SET))}"
                    )
                merged_theme = deepcopy(working["theme"]) if isinstance(working.get("theme"), Mapping) else {}
                for k, v in theme_patch.items():
                    if v is None:
                        merged_theme.pop(k, None)
                    else:
                        merged_theme[k] = v
                working["theme"] = merged_theme or None

        elif op == "set_starter_metrics":
            working["starter_metrics"] = deepcopy(op_item.get("starter_metrics"))

        elif op == "upsert_param":
            param = op_item.get("param")
            if not isinstance(param, Mapping) or not isinstance(param.get("name"), str):
                raise PackageError(f"ops[{idx}] upsert_param requires a 'param' object with 'name'")
            pname = param["name"]
            existing_idx = next((i for i, p in enumerate(working["params"]) if p["name"] == pname), None)
            if existing_idx is not None:
                if "label" in param and "type" in param:
                    working["params"][existing_idx] = deepcopy(dict(param))
                else:
                    merged_p = dict(working["params"][existing_idx])
                    for k, v in param.items():
                        if v is None and k not in {"default", "options_query"}:
                            merged_p.pop(k, None)
                        else:
                            merged_p[k] = deepcopy(v)
                    working["params"][existing_idx] = merged_p
            else:
                pos = op_item.get("index")
                if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos <= len(working["params"]):
                    working["params"].insert(pos, deepcopy(dict(param)))
                else:
                    working["params"].append(deepcopy(dict(param)))

        elif op == "remove_param":
            pname = op_item.get("name")
            if not isinstance(pname, str) or not any(p["name"] == pname for p in working["params"]):
                raise PackageError(f"ops[{idx}] remove_param: parameter {pname!r} does not exist")
            working["params"] = [p for p in working["params"] if p["name"] != pname]

        elif op == "upsert_query":
            qname = op_item.get("name")
            if not isinstance(qname, str) or not qname:
                raise PackageError(f"ops[{idx}] upsert_query requires 'name'")
            if "query" in op_item and isinstance(op_item["query"], Mapping):
                qdef = dict(op_item["query"])
            else:
                qdef = {"sql": op_item.get("sql")}
                if "defaults" in op_item:
                    qdef["defaults"] = op_item["defaults"]
            working["queries"][qname] = deepcopy(qdef)

        elif op == "remove_query":
            qname = op_item.get("name")
            if not isinstance(qname, str) or qname not in working["queries"]:
                raise PackageError(f"ops[{idx}] remove_query: query {qname!r} does not exist")
            del working["queries"][qname]

        elif op == "upsert_dataset":
            vid = op_item.get("view_id")
            ds_name = op_item.get("dataset_id") if op_item.get("dataset_id") is not None else op_item.get("name")
            if not isinstance(vid, str) or not isinstance(ds_name, str) or not ds_name:
                raise PackageError(f"ops[{idx}] upsert_dataset requires 'view_id' and 'dataset_id' (or 'name')")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] upsert_dataset: view {vid!r} does not exist")
            if "dataset" in op_item and isinstance(op_item["dataset"], Mapping):
                ds_def = dict(op_item["dataset"])
            else:
                ds_def = {"sql": op_item.get("sql")}
                if "defaults" in op_item:
                    ds_def["defaults"] = op_item["defaults"]
                if "kind" in op_item:
                    ds_def["kind"] = op_item["kind"]
            datasets = dict(target_view.get("datasets") or {})
            datasets[ds_name] = deepcopy(ds_def)
            target_view["datasets"] = datasets

        elif op == "remove_dataset":
            vid = op_item.get("view_id")
            ds_name = op_item.get("dataset_id") if op_item.get("dataset_id") is not None else op_item.get("name")
            if not isinstance(vid, str) or not isinstance(ds_name, str) or not ds_name:
                raise PackageError(f"ops[{idx}] remove_dataset requires 'view_id' and 'dataset_id' (or 'name')")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] remove_dataset: view {vid!r} does not exist")
            datasets = dict(target_view.get("datasets") or {})
            if ds_name not in datasets:
                raise PackageError(f"ops[{idx}] remove_dataset: dataset {ds_name!r} does not exist on view {vid!r}")
            del datasets[ds_name]
            target_view["datasets"] = datasets

        elif op == "upsert_view":
            view = op_item.get("view")
            if not isinstance(view, Mapping) or not isinstance(view.get("id"), str):
                raise PackageError(f"ops[{idx}] upsert_view requires a 'view' object with 'id'")
            vid = view["id"]
            existing_idx = next((i for i, v in enumerate(working["views"]) if v["id"] == vid), None)
            if existing_idx is not None:
                merged_view = dict(working["views"][existing_idx])
                old_mode = view_mode(merged_view)
                raw_new_mode = view.get("mode")
                if isinstance(raw_new_mode, str):
                    new_mode = raw_new_mode
                elif view.get("blocks") is not None:
                    new_mode = "blocks"
                elif view.get("html") is not None:
                    new_mode = old_mode if old_mode == "editorial" else "sandbox"
                else:
                    new_mode = old_mode
                if new_mode != old_mode:
                    if new_mode == "blocks":
                        for legacy_k in ("html", "css", "js"):
                            merged_view.pop(legacy_k, None)
                    elif new_mode == "sandbox":
                        for blocks_k in ("blocks", "local_controls"):
                            merged_view.pop(blocks_k, None)
                    elif new_mode == "editorial":
                        merged_view.pop("blocks", None)
                        merged_view.pop("js", None)
                    merged_view["mode"] = new_mode
                for k, v in view.items():
                    if v is None:
                        merged_view.pop(k, None)
                    else:
                        merged_view[k] = deepcopy(v)
                working["views"][existing_idx] = merged_view
            else:
                pos = op_item.get("index")
                if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos <= len(working["views"]):
                    working["views"].insert(pos, deepcopy(dict(view)))
                else:
                    working["views"].append(deepcopy(dict(view)))

        elif op == "remove_view":
            vid = op_item.get("id")
            if not isinstance(vid, str) or not any(v["id"] == vid for v in working["views"]):
                raise PackageError(f"ops[{idx}] remove_view: view {vid!r} does not exist")
            working["views"] = [v for v in working["views"] if v["id"] != vid]

        elif op == "reorder_views":
            order = op_item.get("order")
            by_id = {v["id"]: v for v in working["views"]}
            if (
                not isinstance(order, list)
                or len(order) != len(by_id)
                or set(order) != set(by_id.keys())
            ):
                raise PackageError(f"ops[{idx}] reorder_views 'order' must list every existing view id exactly once")
            working["views"] = [by_id[vid] for vid in order]

        elif op == "upsert_block":
            vid = op_item.get("view_id")
            blk = op_item.get("block")
            if not isinstance(vid, str) or not isinstance(blk, Mapping) or not isinstance(blk.get("id"), str):
                raise PackageError(f"ops[{idx}] upsert_block requires 'view_id' and a 'block' object with 'id'")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] upsert_block: view {vid!r} does not exist")
            if view_mode(target_view) != "blocks":
                raise PackageError(f"ops[{idx}] upsert_block requires view {vid!r} to use mode='blocks'")
            blocks = list(target_view.get("blocks") or [])
            bid = blk["id"]
            b_idx = next((i for i, b in enumerate(blocks) if b.get("id") == bid), None)
            pos = op_item.get("index")
            if b_idx is not None:
                if bool(op_item.get("replace")):
                    merged_blk = {k: deepcopy(v) for k, v in blk.items() if v is not None}
                else:
                    old_blk = blocks[b_idx]
                    old_kind = old_blk.get("kind")
                    new_kind = blk.get("kind")
                    if isinstance(new_kind, str) and new_kind != old_kind:
                        # Changing block kind (e.g. heatmap -> custom_sandbox): drop stale
                        # kind-specific fields while keeping common layout/filter metadata.
                        merged_blk = {k: deepcopy(v) for k, v in old_blk.items() if k in COMMON_BLOCK_FIELDS}
                        if new_kind in NATIVE_BLOCK_KINDS:
                            merged_blk.pop("dataset", None)
                            merged_blk.pop("deal_ids_col", None)
                        elif new_kind in {"custom_sandbox", "editorial_html"} and "datasets" in blk and "dataset" not in blk:
                            merged_blk.pop("dataset", None)
                    else:
                        merged_blk = dict(old_blk)
                    for k, v in blk.items():
                        if v is None:
                            merged_blk.pop(k, None)
                        else:
                            merged_blk[k] = deepcopy(v)
                if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos < len(blocks):
                    blocks.pop(b_idx)
                    blocks.insert(pos, merged_blk)
                else:
                    blocks[b_idx] = merged_blk
            else:
                if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos <= len(blocks):
                    blocks.insert(pos, deepcopy(dict(blk)))
                else:
                    blocks.append(deepcopy(dict(blk)))
            target_view["blocks"] = blocks

        elif op == "patch_block":
            vid = op_item.get("view_id")
            bid = op_item.get("block_id") if op_item.get("block_id") is not None else op_item.get("id")
            patch_obj = op_item.get("patch")
            if not isinstance(vid, str) or not isinstance(bid, str) or not bid or not isinstance(patch_obj, Mapping):
                raise PackageError(f"ops[{idx}] patch_block requires 'view_id', 'block_id', and a 'patch' object")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] patch_block: view {vid!r} does not exist")
            if view_mode(target_view) != "blocks":
                raise PackageError(f"ops[{idx}] patch_block requires view {vid!r} to use mode='blocks'")
            blocks = list(target_view.get("blocks") or [])
            b_idx = next((i for i, b in enumerate(blocks) if b.get("id") == bid), None)
            if b_idx is None:
                raise PackageError(f"ops[{idx}] patch_block: block {bid!r} does not exist on view {vid!r}")
            if "id" in patch_obj and patch_obj["id"] != bid:
                raise PackageError(f"ops[{idx}] patch_block cannot change block id from {bid!r} to {patch_obj['id']!r}")
            if "kind" in patch_obj and patch_obj["kind"] is not None and patch_obj["kind"] != blocks[b_idx].get("kind"):
                raise PackageError(
                    f"ops[{idx}] patch_block cannot change block kind from {blocks[b_idx].get('kind')!r} to "
                    f"{patch_obj['kind']!r}; use flip_look or upsert_block instead"
                )
            blocks[b_idx] = _merge_block_patch(blocks[b_idx], patch_obj)
            target_view["blocks"] = blocks

        elif op == "reorder_blocks":
            vid = op_item.get("view_id")
            if not isinstance(vid, str) or not vid:
                raise PackageError(f"ops[{idx}] reorder_blocks requires 'view_id'")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] reorder_blocks: view {vid!r} does not exist")
            if view_mode(target_view) != "blocks":
                raise PackageError(f"ops[{idx}] reorder_blocks requires view {vid!r} to use mode='blocks'")
            blocks = list(target_view.get("blocks") or [])
            by_id = {b["id"]: b for b in blocks if isinstance(b, Mapping) and b.get("id")}
            raw_order = op_item.get("order")
            bid = op_item.get("block_id") if op_item.get("block_id") is not None else op_item.get("id")
            if raw_order is not None:
                if not isinstance(raw_order, list) or not raw_order or not all(isinstance(x, str) for x in raw_order):
                    raise PackageError(f"ops[{idx}] reorder_blocks 'order' must be a non-empty list of block IDs")
                if len(set(raw_order)) != len(raw_order):
                    raise PackageError(f"ops[{idx}] reorder_blocks 'order' contains duplicate block IDs")
                missing_ids = [x for x in raw_order if x not in by_id]
                if missing_ids:
                    raise PackageError(
                        f"ops[{idx}] reorder_blocks references unknown block ID(s) on view {vid!r}: {', '.join(missing_ids)}"
                    )
                order_set = set(raw_order)
                target_view["blocks"] = [by_id[x] for x in raw_order] + [
                    b for b in blocks if b.get("id") not in order_set
                ]
            elif isinstance(bid, str) and bid:
                raw_pos = _coerce_int_str(op_item.get("index"))
                if isinstance(raw_pos, bool) or not isinstance(raw_pos, int) or not (0 <= raw_pos < len(blocks)):
                    raise PackageError(
                        f"ops[{idx}] reorder_blocks 'index' must be an integer between 0 and {max(0, len(blocks) - 1)}"
                    )
                b_idx = next((i for i, b in enumerate(blocks) if b.get("id") == bid), None)
                if b_idx is None:
                    raise PackageError(f"ops[{idx}] reorder_blocks: block {bid!r} does not exist on view {vid!r}")
                moved = blocks.pop(b_idx)
                blocks.insert(raw_pos, moved)
                target_view["blocks"] = blocks
            else:
                raise PackageError(
                    f"ops[{idx}] reorder_blocks requires either 'order' ([block_id, ...]) or ('block_id' and 'index')"
                )

        elif op == "flip_look":
            vid = op_item.get("view_id")
            bid = op_item.get("block_id") if op_item.get("block_id") is not None else op_item.get("id")
            raw_type = (
                op_item.get("type")
                if op_item.get("type") is not None
                else (op_item.get("kind") if op_item.get("kind") is not None else op_item.get("target_kind"))
            )
            if not isinstance(vid, str) or not isinstance(bid, str) or not bid or not isinstance(raw_type, str):
                raise PackageError(f"ops[{idx}] flip_look requires 'view_id', 'block_id', and 'type'")
            target_type = raw_type.strip()
            if target_type not in FLIP_LOOK_TYPES:
                raise PackageError(
                    f"ops[{idx}] flip_look has unsupported type {raw_type!r}; allowed: {', '.join(sorted(FLIP_LOOK_TYPES))}"
                )
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] flip_look: view {vid!r} does not exist")
            if view_mode(target_view) != "blocks":
                raise PackageError(f"ops[{idx}] flip_look requires view {vid!r} to use mode='blocks'")
            blocks = list(target_view.get("blocks") or [])
            b_idx = next((i for i, b in enumerate(blocks) if b.get("id") == bid), None)
            if b_idx is None:
                raise PackageError(f"ops[{idx}] flip_look: block {bid!r} does not exist on view {vid!r}")
            extra_overrides: dict[str, Any] = {}
            if isinstance(op_item.get("overrides"), Mapping):
                extra_overrides.update(op_item["overrides"])
            for ok, ov in op_item.items():
                if ok not in _FLIP_OP_META_KEYS:
                    extra_overrides[ok] = ov
            try:
                blocks[b_idx] = _flip_block_look(
                    blocks[b_idx],
                    target_type,
                    extra_overrides,
                    view_datasets=target_view.get("datasets") or {},
                    pkg_queries=working.get("queries") or {},
                )
            except ValueError as exc:
                raise PackageError(f"ops[{idx}] flip_look: {exc}") from None
            target_view["blocks"] = blocks

        elif op == "add_recipe":
            vid = op_item.get("view_id")
            recipe_id = op_item.get("recipe") if op_item.get("recipe") is not None else op_item.get("recipe_id")
            if not isinstance(vid, str) or not isinstance(recipe_id, str) or not recipe_id.strip():
                raise PackageError(f"ops[{idx}] add_recipe requires 'view_id' and 'recipe'")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] add_recipe: view {vid!r} does not exist")
            if view_mode(target_view) != "blocks":
                raise PackageError(f"ops[{idx}] add_recipe requires view {vid!r} to use mode='blocks'")
            explicit_bid = op_item.get("block_id")
            try:
                resolved = resolve_recipe(
                    recipe_id,
                    block_id=explicit_bid,
                    title=op_item.get("title"),
                    subtitle=op_item.get("subtitle"),
                    span=op_item.get("span"),
                    overrides=op_item.get("overrides"),
                )
            except ValueError as exc:
                raise PackageError(f"ops[{idx}] add_recipe: {exc}") from None
            if resolved["dataset"] is not None:
                datasets = dict(target_view.get("datasets") or {})
                ds_id = resolved["dataset_id"]
                if ds_id not in datasets:
                    datasets[ds_id] = deepcopy(resolved["dataset"])
                target_view["datasets"] = datasets
            blocks = list(target_view.get("blocks") or [])
            new_blk = deepcopy(resolved["block"])
            existing_ids = {b.get("id") for b in blocks if isinstance(b, Mapping)}
            if explicit_bid is None and new_blk.get("id") in existing_ids:
                base_bid = str(new_blk["id"])
                suffix = 2
                while f"{base_bid}_{suffix}" in existing_ids:
                    suffix += 1
                new_blk["id"] = f"{base_bid}_{suffix}"
            pos = _coerce_int_str(op_item.get("index"))
            if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos <= len(blocks):
                blocks.insert(pos, new_blk)
            else:
                blocks.append(new_blk)
            target_view["blocks"] = blocks
            if working.get("extends") != "sales_analytics@v1":
                rec_ds = str(new_blk.get("dataset") or "")
                if rec_ds.startswith("base:"):
                    rec_metric = rec_ds.split(":", 1)[1]
                    sm = list(working.get("starter_metrics") or [])
                    if rec_metric in STARTER_METRIC_SET and rec_metric not in sm:
                        sm.append(rec_metric)
                        working["starter_metrics"] = sm

        elif op == "promote_native_card":
            raw_vid = op_item.get("view_id")
            vid = (
                raw_vid.strip()
                if isinstance(raw_vid, str) and raw_vid.strip()
                else ("sales_analytics" if working.get("extends") == "sales_analytics@v1" else "")
            )
            bid = op_item.get("block_id") if op_item.get("block_id") is not None else op_item.get("id")
            if not vid or not isinstance(bid, str) or not bid.strip():
                raise PackageError(f"ops[{idx}] promote_native_card requires 'view_id' and 'block_id'")
            bid = bid.strip()
            raw_kind = (
                op_item.get("target_kind")
                if op_item.get("target_kind") is not None
                else (op_item.get("type") if op_item.get("type") is not None else op_item.get("kind"))
            )
            target_kind: str | None = None
            if raw_kind is not None:
                if not isinstance(raw_kind, str) or not raw_kind.strip():
                    raise PackageError(f"ops[{idx}] promote_native_card.target_kind must be a non-empty string")
                tk = "geo_map" if raw_kind.strip() == "us_map" else raw_kind.strip()
                if tk not in (BLOCK_KINDS - NATIVE_BLOCK_KINDS - {"custom_sandbox", "editorial_html"}):
                    raise PackageError(
                        f"ops[{idx}] promote_native_card.target_kind {raw_kind!r} must be a Tier-1 block kind"
                    )
                target_kind = tk
            raw_patch = (
                op_item.get("patch")
                if op_item.get("patch") is not None
                else op_item.get("overrides")
            )
            if raw_patch is not None:
                if not isinstance(raw_patch, Mapping):
                    raise PackageError(f"ops[{idx}] promote_native_card.patch must be an object")
                bad_keys = sorted(set(raw_patch.keys()) & _BLOCK_STYLE_FORBIDDEN_KEYS)
                if bad_keys:
                    raise PackageError(
                        f"ops[{idx}] promote_native_card.patch cannot set restricted field(s): {', '.join(bad_keys)}"
                    )
                if raw_patch.get("kind") in {"custom_sandbox", "editorial_html"}:
                    raise PackageError(f"ops[{idx}] promote_native_card cannot promote to {raw_patch.get('kind')!r}")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] promote_native_card: view {vid!r} does not exist")
            if view_mode(target_view) != "blocks":
                raise PackageError(f"ops[{idx}] promote_native_card requires view {vid!r} to use mode='blocks'")
            blocks = list(target_view.get("blocks") or [])
            b_idx = next((i for i, b in enumerate(blocks) if isinstance(b, Mapping) and b.get("id") == bid), None)
            if b_idx is None:
                b_idx = next(
                    (
                        i
                        for i, b in enumerate(blocks)
                        if isinstance(b, Mapping)
                        and b.get("kind") == "native_card"
                        and (b.get("metric") == bid or b.get("card") == f"sales_analytics:{bid}")
                    ),
                    None,
                )
            if b_idx is None:
                raise PackageError(f"ops[{idx}] promote_native_card: block {bid!r} does not exist on view {vid!r}")
            target_b = blocks[b_idx]
            if target_b.get("kind") != "native_card":
                raise PackageError(
                    f"ops[{idx}] promote_native_card: block {bid!r} on view {vid!r} is kind={target_b.get('kind')!r}, not 'native_card'"
                )
            try:
                promoted = promote_native_card_block(target_b, target_kind=target_kind, overrides=raw_patch)
            except ValueError as exc:
                raise PackageError(f"ops[{idx}] promote_native_card failed: {exc}") from None
            blocks[b_idx] = promoted
            target_view["blocks"] = blocks
            if working.get("extends") != "sales_analytics@v1":
                promo_ds = str(promoted.get("dataset") or "")
                if promo_ds.startswith("base:"):
                    promo_metric = promo_ds.split(":", 1)[1]
                    sm = list(working.get("starter_metrics") or [])
                    if promo_metric in STARTER_METRIC_SET and promo_metric not in sm:
                        sm.append(promo_metric)
                        working["starter_metrics"] = sm

        elif op == "remove_block":
            vid = op_item.get("view_id")
            bid = op_item.get("block_id") if op_item.get("block_id") is not None else op_item.get("id")
            if not isinstance(vid, str) or not isinstance(bid, str) or not bid:
                raise PackageError(f"ops[{idx}] remove_block requires 'view_id' and 'block_id' (or 'id')")
            target_view = _ensure_patch_target_view(working, vid)
            if target_view is None:
                raise PackageError(f"ops[{idx}] remove_block: view {vid!r} does not exist")
            blocks = list(target_view.get("blocks") or [])
            if not any(b.get("id") == bid for b in blocks):
                raise PackageError(f"ops[{idx}] remove_block: block {bid!r} does not exist on view {vid!r}")
            target_view["blocks"] = [b for b in blocks if b.get("id") != bid]

        elif op == "upsert_workflow":
            wf = op_item.get("workflow")
            if not isinstance(wf, Mapping) or not isinstance(wf.get("id"), str):
                raise PackageError(f"ops[{idx}] upsert_workflow requires a 'workflow' object with 'id'")
            wid = wf["id"]
            existing = list(working.get("workflows") or [])
            existing_idx = next((i for i, item in enumerate(existing) if item["id"] == wid), None)
            if existing_idx is not None:
                merged_wf = dict(existing[existing_idx])
                for k, v in wf.items():
                    if v is None:
                        merged_wf.pop(k, None)
                    else:
                        merged_wf[k] = deepcopy(v)
                existing[existing_idx] = merged_wf
            else:
                existing.append(deepcopy(dict(wf)))
            working["workflows"] = existing

        elif op == "remove_workflow":
            wid = op_item.get("id")
            existing = list(working.get("workflows") or [])
            if not isinstance(wid, str) or not any(item["id"] == wid for item in existing):
                raise PackageError(f"ops[{idx}] remove_workflow: workflow {wid!r} does not exist")
            remaining = [item for item in existing if item["id"] != wid]
            working["workflows"] = remaining or None

        elif op == "upsert_output":
            out = op_item.get("output")
            if not isinstance(out, Mapping) or not isinstance(out.get("id"), str):
                raise PackageError(f"ops[{idx}] upsert_output requires an 'output' object with 'id'")
            oid = out["id"]
            existing = list(working.get("outputs") or [])
            existing_idx = next((i for i, item in enumerate(existing) if item["id"] == oid), None)
            if existing_idx is not None:
                merged_out = dict(existing[existing_idx])
                for k, v in out.items():
                    if v is None:
                        merged_out.pop(k, None)
                    else:
                        merged_out[k] = deepcopy(v)
                existing[existing_idx] = merged_out
            else:
                existing.append(deepcopy(dict(out)))
            working["outputs"] = existing

        elif op == "remove_output":
            oid = op_item.get("id")
            existing = list(working.get("outputs") or [])
            if not isinstance(oid, str) or not any(item["id"] == oid for item in existing):
                raise PackageError(f"ops[{idx}] remove_output: output {oid!r} does not exist")
            remaining = [item for item in existing if item["id"] != oid]
            working["outputs"] = remaining or None

        elif op == "upsert_scenario":
            scen = op_item.get("scenario")
            if not isinstance(scen, Mapping) or not isinstance(scen.get("id"), str):
                raise PackageError(f"ops[{idx}] upsert_scenario requires a 'scenario' object with 'id'")
            sid = scen["id"]
            existing = list(working.get("scenarios") or [])
            existing_idx = next((i for i, item in enumerate(existing) if item["id"] == sid), None)
            if existing_idx is not None:
                merged_s = dict(existing[existing_idx])
                for k, v in scen.items():
                    if v is None:
                        merged_s.pop(k, None)
                    else:
                        merged_s[k] = deepcopy(v)
                existing[existing_idx] = merged_s
            else:
                existing.append(deepcopy(dict(scen)))
            working["scenarios"] = existing

        elif op == "remove_scenario":
            sid = op_item.get("id")
            existing = list(working.get("scenarios") or [])
            if not isinstance(sid, str) or not any(item["id"] == sid for item in existing):
                raise PackageError(f"ops[{idx}] remove_scenario: scenario {sid!r} does not exist")
            remaining = [item for item in existing if item["id"] != sid]
            working["scenarios"] = remaining or None

        elif op == "set_rules":
            raw_r = op_item.get("rules")
            if raw_r is None:
                working.pop("rules", None)
            elif not isinstance(raw_r, list):
                raise PackageError(f"ops[{idx}] set_rules requires 'rules' to be a list or null")
            else:
                working["rules"] = deepcopy(raw_r)

        elif op == "upsert_rule":
            rule = op_item.get("rule")
            if not isinstance(rule, Mapping) or not isinstance(rule.get("id"), str):
                raise PackageError(f"ops[{idx}] upsert_rule requires a 'rule' object with 'id'")
            rid = rule["id"]
            existing = list(working.get("rules") or [])
            existing_idx = next((i for i, item in enumerate(existing) if item.get("id") == rid), None)
            if existing_idx is not None:
                existing[existing_idx] = deepcopy(dict(rule))
            else:
                pos = op_item.get("index")
                if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos <= len(existing):
                    existing.insert(pos, deepcopy(dict(rule)))
                else:
                    existing.append(deepcopy(dict(rule)))
            working["rules"] = existing

        elif op == "remove_rule":
            rid = op_item.get("id")
            existing = list(working.get("rules") or [])
            if not isinstance(rid, str) or not any(item.get("id") == rid for item in existing):
                raise PackageError(f"ops[{idx}] remove_rule: rule {rid!r} does not exist")
            remaining = [item for item in existing if item.get("id") != rid]
            if remaining:
                working["rules"] = remaining
            else:
                working.pop("rules", None)

        elif op == "set_slots":
            raw_s = op_item.get("slots")
            replace = bool(op_item.get("replace", False))
            if raw_s is None:
                working.pop("slots", None)
            elif not isinstance(raw_s, Mapping):
                raise PackageError(f"ops[{idx}] set_slots requires 'slots' to be an object or null")
            else:
                merged_slots = {} if replace else dict(working.get("slots") or {})
                for sk, sv in raw_s.items():
                    if sv is None:
                        merged_slots.pop(sk, None)
                    else:
                        merged_slots[sk] = sv
                if merged_slots:
                    working["slots"] = merged_slots
                else:
                    working.pop("slots", None)

    return validate_spec(working, sql_validator=sql_validator)


def _format_weight_pct(val: Any) -> str:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return f"{val}%"
    if num.is_integer():
        return f"{int(num)}%"
    return f"{num:.1f}%"


def _summarize_config_op(cfg: Any) -> str:
    if cfg is None:
        return "Reset package assumptions to defaults"
    if not isinstance(cfg, Mapping) or not cfg:
        return "Updated package assumptions"
    parts: list[str] = []
    pacing = cfg.get("pacing") if isinstance(cfg.get("pacing"), Mapping) else None
    curve = (
        pacing.get("curve")
        if pacing and isinstance(pacing.get("curve"), Mapping)
        else (cfg.get("pacing_curve") if isinstance(cfg.get("pacing_curve"), Mapping) else None)
    )
    if curve is not None:
        ctype = str(curve.get("type") or "linear")
        if ctype == "linear":
            parts.append("Updated pacing curve to Linear")
        elif ctype == "monthly_weights" and isinstance(curve.get("weights"), list):
            w_str = ", ".join(_format_weight_pct(w) for w in curve["weights"])
            parts.append(f"Updated pacing curve to Monthly Weights [{w_str}]")
        else:
            parts.append(f"Updated pacing curve to {_format_curve_summary(curve)}")
    if pacing and "run_rate_method" in pacing and pacing["run_rate_method"] is not None:
        parts.append(f"Updated run-rate method to {pacing['run_rate_method']}")
    if pacing and "goal_pacing" in pacing:
        parts.append("Updated pacing view mode")
    if "thresholds" in cfg or "coverage_green" in cfg or "coverage_amber" in cfg or "threshold_overrides" in cfg:
        parts.append("Updated status & coverage thresholds")
    if "coverage" in cfg or "compare" in cfg:
        parts.append("Updated coverage assumptions")
    if "scope" in cfg or any(
        k in cfg for k in ("exclude_deal_types", "include_deal_types", "min_deal_amount", "max_deal_amount", "revenue_field")
    ):
        parts.append("Updated scope & deal exclusions")
    if "trends" in cfg:
        parts.append("Updated sales trend windows")
    if "where_we_win" in cfg:
        parts.append("Updated where-we-win rules")
    if "materiality" in cfg:
        parts.append("Updated materiality gates")
    if not parts:
        keys = ", ".join(sorted(str(k) for k in cfg)[:3])
        parts.append(f"Updated assumptions ({keys})")
    return "; ".join(parts)


def summarize_edit_ops(ops: Sequence[Mapping[str, Any]]) -> str:
    """Return a concise, human-readable summary of atomic edit ops for updateModelContext()."""
    if not isinstance(ops, Sequence) or isinstance(ops, (str, bytes)) or not ops:
        return "Updated package"
    parts: list[str] = []
    for item in ops:
        if not isinstance(item, Mapping):
            continue
        op = str(item.get("op") or "").strip()
        if op == "patch_block":
            bid = str(item.get("block_id") or item.get("id") or "block")
            patch = item.get("patch") if isinstance(item.get("patch"), Mapping) else {}
            details: list[str] = []
            if "title" in patch:
                tval = patch["title"]
                details.append(f"title='{tval}'" if isinstance(tval, str) and tval.strip() else "cleared title")
            if "subtitle" in patch:
                details.append("subtitle")
            if "span" in patch:
                details.append(f"span={patch['span']}")
            if "hidden" in patch:
                details.append("hidden" if patch["hidden"] else "shown")
            other_keys = [k for k in patch if k not in {"title", "subtitle", "span", "hidden"}]
            if other_keys:
                details.append(", ".join(other_keys[:3]))
            if len(details) == 1 and "title" in patch and isinstance(patch["title"], str) and patch["title"].strip():
                parts.append(f"Renamed '{bid}' to '{patch['title'].strip()}'")
            elif len(details) == 1 and "span" in patch:
                parts.append(f"Resized '{bid}' to span={patch['span']}")
            elif len(details) == 1 and "hidden" in patch:
                parts.append(f"{'Hid' if patch['hidden'] else 'Restored'} block '{bid}'")
            elif details:
                parts.append(f"Updated '{bid}' ({', '.join(details)})")
            else:
                parts.append(f"Updated block '{bid}'")
        elif op == "reorder_blocks":
            bid = item.get("block_id") if item.get("block_id") is not None else item.get("id")
            idx = item.get("index")
            if isinstance(bid, str) and bid and isinstance(idx, int) and not isinstance(idx, bool):
                parts.append(f"Moved '{bid}' to position {idx + 1}")
            else:
                vid = str(item.get("view_id") or "view")
                parts.append(f"Reordered blocks in '{vid}'")
        elif op == "flip_look":
            bid = str(item.get("block_id") or item.get("id") or "block")
            target_type = str(item.get("type") or item.get("kind") or item.get("target_kind") or "chart")
            parts.append(f"Flipped '{bid}' to {target_type}")
        elif op == "promote_native_card":
            bid = str(item.get("block_id") or item.get("id") or "card")
            target_kind = item.get("target_kind") or item.get("type") or "Tier-1 block"
            parts.append(f"Promoted '{bid}' to {target_kind}")
        elif op == "add_recipe":
            rid = str(item.get("recipe") or item.get("recipe_id") or "").strip()
            recipe = RECIPES.get(rid)
            if recipe is not None:
                r_title = (
                    item["title"].strip()
                    if isinstance(item.get("title"), str) and item["title"].strip()
                    else str(recipe["title"])
                )
                r_kind = str(recipe["block"]["kind"])
                r_span = item.get("span") if item.get("span") is not None else recipe["block"].get("span", 12)
                parts.append(f"Added {r_title} ({r_kind}, span={r_span})")
            else:
                parts.append(f"Added recipe '{rid}'")
        elif op == "set_config":
            parts.append(_summarize_config_op(item.get("config")))
        elif op == "remove_block":
            bid = str(item.get("block_id") or item.get("id") or "block")
            parts.append(f"Removed block '{bid}'")
        elif op == "upsert_block":
            blk = item.get("block") if isinstance(item.get("block"), Mapping) else {}
            bid = str(blk.get("id") or "block")
            bkind = blk.get("kind")
            parts.append(f"Updated block '{bid}' ({bkind})" if bkind else f"Updated block '{bid}'")
        elif op == "upsert_view":
            vobj = item.get("view") if isinstance(item.get("view"), Mapping) else {}
            vid = str(vobj.get("id") or "view")
            keys = set(vobj.keys()) - {"id"}
            if keys == {"hidden"}:
                parts.append(f"{'Hid' if vobj.get('hidden') else 'Restored'} tab '{vid}'")
            elif keys == {"title"} and isinstance(vobj.get("title"), str) and vobj["title"].strip():
                parts.append(f"Renamed tab '{vid}' to '{vobj['title'].strip()}'")
            else:
                parts.append(f"Updated tab '{vid}'")
        elif op == "remove_view":
            vid = str(item.get("id") or "view")
            parts.append(f"Removed tab '{vid}'")
        elif op == "reorder_views":
            parts.append("Reordered tabs")
        elif op == "set_theme":
            parts.append("Reset package theme" if item.get("theme") is None else "Updated package theme")
        elif op in {"set_meta", "set_metadata"}:
            meta = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else item
            if isinstance(meta.get("title"), str) and meta["title"].strip():
                parts.append(f"Renamed package to '{meta['title'].strip()}'")
            else:
                parts.append("Updated package metadata")
        else:
            parts.append(f"Applied {op or 'edit'}")
    if not parts:
        return "Updated package"
    if len(parts) > 3:
        return "; ".join(parts[:3]) + f" (+{len(parts) - 3} more)"
    return "; ".join(parts)


LAYOUT_CHANGE_KINDS: frozenset[str] = frozenset({
    "base_story",
    "base_kpi_strip",
    "base_kpi",
    "base_section",
    "view",
    "block",
    "block_kpi",
    "block_style",
    "promote_native_card",
})
_BLOCK_STYLE_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "id",
    "html",
    "css",
    "js",
    "datasets",
    "query_refs",
    "geo_packs",
    "sql",
})
MAX_LAYOUT_CHANGES = 64


def effective_base_sections(base_views: Mapping[str, Any] | None) -> list[str]:
    """Return the visible Sales Analytics base section IDs implied by base_views."""
    bv = base_views if isinstance(base_views, Mapping) else {}
    hidden_set = set(bv.get("hidden") or ())
    if "enabled" in bv and bv["enabled"] is not None:
        return [m for m in bv["enabled"] if m not in hidden_set]
    return [m for m in DEFAULT_BASE_SECTIONS if m not in hidden_set]


def _effective_hidden_kpis(base_views: Mapping[str, Any] | None) -> set[str]:
    bv = base_views if isinstance(base_views, Mapping) else {}
    if bv.get("kpi_strip") is False:
        return set(BASE_KPI_IDS)
    return set(bv.get("hidden_kpis") or ())


def apply_layout_changes(
    spec: Mapping[str, Any],
    *,
    changes: Sequence[Mapping[str, Any]] | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Apply non-destructive visibility toggles or reset default layout on a Package v2 spec."""
    working = deepcopy(dict(spec))
    extends_rp = working.get("extends") == "sales_analytics@v1"

    if reset:
        working["base_views"] = None
        for v in working.get("views") or []:
            if isinstance(v, dict):
                v.pop("hidden", None)
                for blk in v.get("blocks") or []:
                    if isinstance(blk, dict):
                        blk.pop("hidden", None)
                        if blk.get("kind") == "kpi_strip" and isinstance(blk.get("items"), list):
                            for item in blk["items"]:
                                if isinstance(item, dict):
                                    item.pop("hidden", None)
        if not changes:
            return validate_spec(working)

    if not isinstance(changes, Sequence) or isinstance(changes, (str, bytes)) or not (1 <= len(changes) <= MAX_LAYOUT_CHANGES):
        raise PackageError(f"changes must be a list of 1 to {MAX_LAYOUT_CHANGES} layout change objects")

    bv: dict[str, Any] = deepcopy(dict(working.get("base_views") or {})) if extends_rp else {}
    for idx, ch in enumerate(changes):
        if not isinstance(ch, Mapping):
            raise PackageError(f"changes[{idx}] must be an object")
        kind = ch.get("kind")
        if not isinstance(kind, str) or kind not in LAYOUT_CHANGE_KINDS:
            raise PackageError(
                f"changes[{idx}].kind must be one of: {', '.join(sorted(LAYOUT_CHANGE_KINDS))}"
            )
        hidden = ch.get("hidden")
        if kind in {"block_style", "promote_native_card"}:
            if hidden is not None and not isinstance(hidden, bool):
                raise PackageError(f"changes[{idx}].hidden must be a boolean when provided")
        elif not isinstance(hidden, bool):
            raise PackageError(f"changes[{idx}].hidden must be a boolean")

        if kind in {"base_story", "base_kpi_strip", "base_kpi", "base_section"}:
            if not extends_rp:
                raise PackageError(f"changes[{idx}] kind '{kind}' requires extends='sales_analytics@v1'")
            if kind == "base_story":
                if hidden:
                    bv["story"] = False
                else:
                    bv.pop("story", None)
            elif kind == "base_kpi_strip":
                if hidden:
                    bv["kpi_strip"] = False
                else:
                    bv.pop("kpi_strip", None)
                    if set(bv.get("hidden_kpis") or ()) == BASE_KPI_ID_SET:
                        bv.pop("hidden_kpis", None)
            elif kind == "base_kpi":
                kpi_id = ch.get("id")
                if not isinstance(kpi_id, str) or kpi_id not in BASE_KPI_ID_SET:
                    raise PackageError(
                        f"changes[{idx}].id must be one of: {', '.join(BASE_KPI_IDS)}"
                    )
                cur_hidden = _effective_hidden_kpis(bv)
                if hidden:
                    cur_hidden.add(kpi_id)
                else:
                    cur_hidden.discard(kpi_id)
                    bv.pop("kpi_strip", None)
                ordered = [k for k in BASE_KPI_IDS if k in cur_hidden]
                if ordered:
                    bv["hidden_kpis"] = ordered
                else:
                    bv.pop("hidden_kpis", None)
            elif kind == "base_section":
                metric_id = ch.get("id")
                if not isinstance(metric_id, str) or metric_id not in STARTER_METRIC_SET:
                    raise PackageError(
                        f"changes[{idx}].id must be one of: {', '.join(STARTER_METRICS)}"
                    )
                visible = effective_base_sections(bv)
                if hidden:
                    visible = [m for m in visible if m != metric_id]
                elif metric_id not in visible:
                    visible = [m for m in STARTER_METRICS if m in set(visible) or m == metric_id]
                if set(visible) == set(DEFAULT_BASE_SECTIONS) and len(visible) == len(DEFAULT_BASE_SECTIONS):
                    bv.pop("enabled", None)
                    bv.pop("hidden", None)
                elif visible and set(visible) < set(DEFAULT_BASE_SECTIONS):
                    bv.pop("enabled", None)
                    bv["hidden"] = [m for m in DEFAULT_BASE_SECTIONS if m not in set(visible)]
                else:
                    bv.pop("hidden", None)
                    bv["enabled"] = visible
                for opt_metric in ("coverage", "sales_trends"):
                    if opt_metric in visible:
                        sm = list(working.get("starter_metrics") or [])
                        if opt_metric not in sm:
                            sm.append(opt_metric)
                            working["starter_metrics"] = sm

        elif kind == "view":
            vid = ch.get("id")
            if not isinstance(vid, str) or not vid:
                raise PackageError(f"changes[{idx}] view requires 'id'")
            target_v = next((v for v in working.get("views") or [] if v.get("id") == vid), None)
            if target_v is None:
                raise PackageError(f"changes[{idx}]: view {vid!r} does not exist")
            if hidden:
                target_v["hidden"] = True
            else:
                target_v.pop("hidden", None)

        elif kind == "block":
            vid = ch.get("view_id")
            bid = ch.get("id")
            if not isinstance(vid, str) or not isinstance(bid, str) or not vid or not bid:
                raise PackageError(f"changes[{idx}] block requires 'view_id' and 'id'")
            target_v = next((v for v in working.get("views") or [] if v.get("id") == vid), None)
            if target_v is None:
                raise PackageError(f"changes[{idx}]: view {vid!r} does not exist")
            if view_mode(target_v) != "blocks":
                raise PackageError(f"changes[{idx}]: view {vid!r} does not use mode='blocks'")
            target_b = next((b for b in target_v.get("blocks") or [] if b.get("id") == bid), None)
            if target_b is None:
                raise PackageError(f"changes[{idx}]: block {bid!r} does not exist on view {vid!r}")
            if hidden:
                target_b["hidden"] = True
            else:
                target_b.pop("hidden", None)

        elif kind == "block_kpi":
            vid = ch.get("view_id")
            bid = ch.get("block_id")
            item_idx = ch.get("index")
            if (
                not isinstance(vid, str) or not isinstance(bid, str)
                or isinstance(item_idx, bool) or not isinstance(item_idx, int)
            ):
                raise PackageError(f"changes[{idx}] block_kpi requires 'view_id', 'block_id', and integer 'index'")
            target_v = next((v for v in working.get("views") or [] if v.get("id") == vid), None)
            if target_v is None:
                raise PackageError(f"changes[{idx}]: view {vid!r} does not exist")
            target_b = next((b for b in target_v.get("blocks") or [] if b.get("id") == bid), None)
            if target_b is None or target_b.get("kind") != "kpi_strip":
                raise PackageError(f"changes[{idx}]: kpi_strip block {bid!r} does not exist on view {vid!r}")
            items = target_b.get("items")
            if not isinstance(items, list) or not (0 <= item_idx < len(items)):
                raise PackageError(f"changes[{idx}]: kpi_strip item index {item_idx} out of range")
            if hidden:
                items[item_idx]["hidden"] = True
            else:
                items[item_idx].pop("hidden", None)

        elif kind == "block_style":
            vid = ch.get("view_id")
            bid = ch.get("id")
            patch = ch.get("patch")
            if not isinstance(vid, str) or not isinstance(bid, str) or not vid.strip() or not bid.strip():
                raise PackageError(f"changes[{idx}] block_style requires 'view_id' and 'id'")
            if not isinstance(patch, Mapping) or not patch:
                raise PackageError(f"changes[{idx}] block_style requires a non-empty 'patch' object")
            bad_keys = sorted(set(patch.keys()) & _BLOCK_STYLE_FORBIDDEN_KEYS)
            if bad_keys:
                raise PackageError(
                    f"changes[{idx}] block_style.patch cannot modify restricted field(s): {', '.join(bad_keys)}"
                )
            vid = vid.strip()
            bid = bid.strip()
            target_v = next((v for v in working.get("views") or [] if v.get("id") == vid), None)
            if target_v is None and vid == "sales_analytics" and extends_rp:
                working["base_views"] = bv if bv else None
                target_v = materialize_default_pulse_view(working)
                working.setdefault("views", [])
                working["views"].insert(0, target_v)
            if target_v is None:
                raise PackageError(f"changes[{idx}]: view {vid!r} does not exist")
            if view_mode(target_v) != "blocks":
                raise PackageError(f"changes[{idx}]: view {vid!r} does not use mode='blocks'")
            blocks_list = list(target_v.get("blocks") or [])
            b_idx = next((i for i, b in enumerate(blocks_list) if isinstance(b, Mapping) and b.get("id") == bid), None)
            if b_idx is None:
                raise PackageError(f"changes[{idx}]: block {bid!r} does not exist on view {vid!r}")
            old_blk = blocks_list[b_idx]
            old_kind = old_blk.get("kind")
            new_kind = patch.get("kind")
            if new_kind is not None:
                if not isinstance(new_kind, str) or new_kind not in BLOCK_KINDS or new_kind in {"custom_sandbox", "editorial_html"}:
                    raise PackageError(
                        f"changes[{idx}] block_style.patch.kind {new_kind!r} is not allowed in layout edits"
                    )
            if isinstance(new_kind, str) and new_kind != old_kind:
                keep_keys = COMMON_BLOCK_FIELDS | BLOCK_KIND_FIELDS[new_kind]
                merged_blk = {k: deepcopy(v) for k, v in old_blk.items() if k in keep_keys}
                if new_kind in NATIVE_BLOCK_KINDS:
                    merged_blk.pop("dataset", None)
            else:
                merged_blk = deepcopy(dict(old_blk))
            for pk, pv in patch.items():
                if pv is None:
                    merged_blk.pop(pk, None)
                else:
                    merged_blk[pk] = deepcopy(pv)
            if isinstance(hidden, bool):
                if hidden:
                    merged_blk["hidden"] = True
                else:
                    merged_blk.pop("hidden", None)
            blocks_list[b_idx] = merged_blk
            target_v["blocks"] = blocks_list

        elif kind == "promote_native_card":
            raw_vid = ch.get("view_id")
            vid = raw_vid.strip() if isinstance(raw_vid, str) and raw_vid.strip() else ("sales_analytics" if extends_rp else "")
            bid = ch.get("id")
            if not vid or not isinstance(bid, str) or not bid.strip():
                raise PackageError(f"changes[{idx}] promote_native_card requires 'view_id' and 'id'")
            bid = bid.strip()
            target_kind = ch.get("target_kind")
            if target_kind is not None:
                if (
                    not isinstance(target_kind, str)
                    or not target_kind.strip()
                    or target_kind.strip() not in (BLOCK_KINDS - NATIVE_BLOCK_KINDS - {"custom_sandbox", "editorial_html"})
                ):
                    raise PackageError(
                        f"changes[{idx}] promote_native_card.target_kind {target_kind!r} must be a Tier-1 block kind"
                    )
                target_kind = target_kind.strip()
            patch = ch.get("patch")
            if patch is not None:
                if not isinstance(patch, Mapping):
                    raise PackageError(f"changes[{idx}] promote_native_card.patch must be an object")
                bad_keys = sorted(set(patch.keys()) & _BLOCK_STYLE_FORBIDDEN_KEYS)
                if bad_keys:
                    raise PackageError(
                        f"changes[{idx}] promote_native_card.patch cannot set restricted field(s): {', '.join(bad_keys)}"
                    )
                if patch.get("kind") in {"custom_sandbox", "editorial_html"}:
                    raise PackageError(f"changes[{idx}] promote_native_card cannot promote to {patch.get('kind')!r}")
            target_v = next((v for v in working.get("views") or [] if v.get("id") == vid), None)
            if target_v is None and vid == "sales_analytics" and extends_rp:
                working["base_views"] = bv if bv else None
                target_v = materialize_default_pulse_view(working)
                if bid in STARTER_METRIC_SET and not any(
                    isinstance(b, Mapping)
                    and (b.get("id") == bid or b.get("metric") == bid or b.get("card") == f"sales_analytics:{bid}")
                    for b in target_v["blocks"]
                ):
                    target_v["blocks"].append({
                        "id": bid,
                        "kind": "native_card",
                        "metric": bid,
                        "span": 12,
                    })
                    sm = list(working.get("starter_metrics") or [])
                    if bid not in sm:
                        sm.append(bid)
                        working["starter_metrics"] = sm
                working.setdefault("views", [])
                working["views"].insert(0, target_v)
            if target_v is None:
                raise PackageError(f"changes[{idx}]: view {vid!r} does not exist")
            if view_mode(target_v) != "blocks":
                raise PackageError(f"changes[{idx}]: view {vid!r} does not use mode='blocks'")
            blocks_list = list(target_v.get("blocks") or [])
            b_idx = next(
                (i for i, b in enumerate(blocks_list) if isinstance(b, Mapping) and b.get("id") == bid),
                None,
            )
            if b_idx is None:
                b_idx = next(
                    (
                        i
                        for i, b in enumerate(blocks_list)
                        if isinstance(b, Mapping)
                        and b.get("kind") == "native_card"
                        and (b.get("metric") == bid or b.get("card") == f"sales_analytics:{bid}")
                    ),
                    None,
                )
            if b_idx is None:
                raise PackageError(f"changes[{idx}]: native_card block {bid!r} does not exist on view {vid!r}")
            target_b = blocks_list[b_idx]
            if target_b.get("kind") != "native_card":
                raise PackageError(
                    f"changes[{idx}]: block {bid!r} on view {vid!r} is kind={target_b.get('kind')!r}, not 'native_card'"
                )
            try:
                promoted = promote_native_card_block(target_b, target_kind=target_kind, overrides=patch)
            except ValueError as exc:
                raise PackageError(f"changes[{idx}] promote_native_card failed: {exc}") from None
            if isinstance(hidden, bool):
                if hidden:
                    promoted["hidden"] = True
                else:
                    promoted.pop("hidden", None)
            blocks_list[b_idx] = promoted
            target_v["blocks"] = blocks_list
            if not extends_rp:
                promo_ds = str(promoted.get("dataset") or "")
                if promo_ds.startswith("base:"):
                    promo_metric = promo_ds.split(":", 1)[1]
                    sm = list(working.get("starter_metrics") or [])
                    if promo_metric in STARTER_METRIC_SET and promo_metric not in sm:
                        sm.append(promo_metric)
                        working["starter_metrics"] = sm

    if extends_rp:
        working["base_views"] = bv if bv else None
    return validate_spec(working)


def _diff_base_views(
    before_bv: Mapping[str, Any] | None,
    after_bv: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    b = before_bv if isinstance(before_bv, Mapping) else {}
    a = after_bv if isinstance(after_bv, Mapping) else {}
    entries: list[dict[str, Any]] = []

    b_story = b.get("story") is not False
    a_story = a.get("story") is not False
    if b_story != a_story:
        entries.append({
            "kind": "base_views",
            "target": "base_views.story",
            "action": "hidden" if not a_story else "restored",
            "detail": "Hid Story summary" if not a_story else "Restored Story summary",
        })

    b_strip = b.get("kpi_strip") is not False
    a_strip = a.get("kpi_strip") is not False
    b_hk = _effective_hidden_kpis(b)
    a_hk = _effective_hidden_kpis(a)
    if not b_strip and a_strip and not a_hk:
        entries.append({
            "kind": "base_views",
            "target": "base_views.kpi_strip",
            "action": "restored",
            "detail": "Restored KPI strip",
        })
    elif b_strip and not a_strip and not b_hk:
        entries.append({
            "kind": "base_views",
            "target": "base_views.kpi_strip",
            "action": "hidden",
            "detail": "Hid KPI strip",
        })
    else:
        for kid in BASE_KPI_IDS:
            if kid not in b_hk and kid in a_hk:
                entries.append({
                    "kind": "base_views",
                    "target": f"base_views.kpi.{kid}",
                    "action": "hidden",
                    "detail": f"Hid KPI '{BASE_KPI_LABELS[kid]}'",
                })
            elif kid in b_hk and kid not in a_hk:
                entries.append({
                    "kind": "base_views",
                    "target": f"base_views.kpi.{kid}",
                    "action": "restored",
                    "detail": f"Restored KPI '{BASE_KPI_LABELS[kid]}'",
                })

    if b.get("attention_strip") != a.get("attention_strip"):
        hid = a.get("attention_strip") is False
        entries.append({
            "kind": "base_views",
            "target": "base_views.attention_strip",
            "action": "hidden" if hid else "restored",
            "detail": "Hid attention strip" if hid else "Restored attention strip",
        })

    b_sec = set(effective_base_sections(b))
    a_sec = set(effective_base_sections(a))
    for mid in STARTER_METRICS:
        lbl = BASE_SECTION_LABELS.get(mid, mid)
        if mid in b_sec and mid not in a_sec:
            entries.append({
                "kind": "base_views",
                "target": f"base_views.section.{mid}",
                "action": "hidden",
                "detail": f"Hid section '{lbl}'",
            })
        elif mid not in b_sec and mid in a_sec:
            entries.append({
                "kind": "base_views",
                "target": f"base_views.section.{mid}",
                "action": "restored",
                "detail": f"Restored section '{lbl}'",
            })

    if not entries and b != a:
        entries.append({
            "kind": "base_views",
            "target": "base_views",
            "action": "updated",
            "detail": "Updated base_views",
        })
    return entries


def layout_change_note(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    reset: bool = False,
) -> str:
    """Build a crisp changelog save_note summarizing layout visibility, style, and promotion changes."""
    diff = diff_specs(before, after)
    details = [
        str(ch["detail"])
        for ch in diff["changes"]
        if ch.get("action") in {"hidden", "restored"} and ch.get("detail")
    ]
    if reset:
        return "Restored default layout"
    if details:
        if len(details) == 1:
            return details[0][:MAX_SAVE_NOTE_CHARS]
        if len(details) <= 3:
            joined = "; ".join(details)
            if len(joined) <= 220:
                return joined
        return f"Updated layout ({len(details)} visibility changes)"

    # Summarize newly promoted native cards (including when sales_analytics Tab 1 auto-materialized)
    promo_notes: list[str] = []
    before_vids = {v.get("id") for v in (before.get("views") or []) if isinstance(v, Mapping)}
    for v in after.get("views") or []:
        if not isinstance(v, Mapping):
            continue
        vid = v.get("id")
        if vid == "sales_analytics" and "sales_analytics" not in before_vids:
            for blk in v.get("blocks") or []:
                if (
                    isinstance(blk, Mapping)
                    and isinstance(blk.get("dataset"), str)
                    and blk["dataset"] in BASE_DATASET_IDS
                ):
                    blbl = blk.get("title") or BASE_SECTION_LABELS.get(blk["dataset"].split(":", 1)[1], blk.get("id"))
                    bkind = str(blk.get("kind") or "chart")
                    suffix = "" if bkind == "table" else " chart"
                    promo_notes.append(f"Promoted '{blbl}' to {bkind}{suffix}")
    if promo_notes:
        if len(promo_notes) == 1:
            return promo_notes[0][:MAX_SAVE_NOTE_CHARS]
        if len(promo_notes) <= 3:
            joined = "; ".join(promo_notes)
            if len(joined) <= 220:
                return joined
        return f"Promoted {len(promo_notes)} native cards"

    block_details = [
        str(ch["detail"])
        for ch in diff["changes"]
        if ch.get("kind") == "block" and ch.get("action") == "updated" and ch.get("detail")
    ]
    if block_details:
        if len(block_details) == 1:
            return block_details[0][:MAX_SAVE_NOTE_CHARS]
        if len(block_details) <= 3:
            joined = "; ".join(block_details)
            if len(joined) <= 220:
                return joined
        return f"Updated {len(block_details)} blocks"

    return diff["summary"] if diff["changed"] else "Updated layout"


def diff_specs(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Compute a human- and agent-readable semantic diff between two canonical Package v2 specs."""
    changes: list[dict[str, Any]] = []
    counts = {
        "views_added": 0, "views_updated": 0, "views_removed": 0,
        "queries_added": 0, "queries_updated": 0, "queries_removed": 0,
        "workflows_added": 0, "workflows_updated": 0, "workflows_removed": 0,
        "other": 0,
    }

    for field in ("title", "summary", "when_to_use", "pipeline", "extends", "base_views", "starter_metrics", "theme"):
        bval, aval = before.get(field), after.get(field)
        if bval != aval:
            if field == "base_views":
                bv_entries = _diff_base_views(bval, aval)
                counts["other"] += len(bv_entries)
                changes.extend(bv_entries)
            else:
                counts["other"] += 1
                changes.append({
                    "kind": field,
                    "target": field,
                    "action": "updated",
                    "detail": f"Updated {field}",
                })

    # Config keys diff
    bcfg = before.get("config") or {}
    acfg = after.get("config") or {}
    for key in sorted(set(bcfg.keys()) | set(acfg.keys())):
        if key not in bcfg:
            counts["other"] += 1
            changes.append({"kind": "config", "target": key, "action": "added", "detail": f"Set config.{key}"})
        elif key not in acfg:
            counts["other"] += 1
            changes.append({"kind": "config", "target": key, "action": "removed", "detail": f"Removed config.{key}"})
        elif bcfg[key] != acfg[key]:
            counts["other"] += 1
            changes.append({"kind": "config", "target": key, "action": "updated", "detail": f"Updated config.{key}"})

    # Params diff
    bparams = {p["name"]: p for p in before.get("params") or []}
    aparams = {p["name"]: p for p in after.get("params") or []}
    for pname in sorted(set(bparams.keys()) | set(aparams.keys())):
        if pname not in bparams:
            counts["other"] += 1
            changes.append({"kind": "param", "target": pname, "action": "added", "detail": f"Added filter parameter '{pname}'"})
        elif pname not in aparams:
            counts["other"] += 1
            changes.append({"kind": "param", "target": pname, "action": "removed", "detail": f"Removed filter parameter '{pname}'"})
        elif bparams[pname] != aparams[pname]:
            counts["other"] += 1
            changes.append({"kind": "param", "target": pname, "action": "updated", "detail": f"Updated filter parameter '{pname}'"})

    # Queries diff
    bqueries = before.get("queries") or {}
    aqueries = after.get("queries") or {}
    for qname in sorted(set(bqueries.keys()) | set(aqueries.keys())):
        if qname not in bqueries:
            counts["queries_added"] += 1
            changes.append({"kind": "query", "target": qname, "action": "added", "detail": f"Added SQL query '{qname}'"})
        elif qname not in aqueries:
            counts["queries_removed"] += 1
            changes.append({"kind": "query", "target": qname, "action": "removed", "detail": f"Removed SQL query '{qname}'"})
        elif bqueries[qname] != aqueries[qname]:
            counts["queries_updated"] += 1
            changes.append({"kind": "query", "target": qname, "action": "updated", "detail": f"Updated SQL query '{qname}'"})

    # Views diff + reorder detection
    bviews_list = list(before.get("views") or [])
    aviews_list = list(after.get("views") or [])
    bviews = {v["id"]: v for v in bviews_list}
    aviews = {v["id"]: v for v in aviews_list}
    for v in aviews_list:
        vid = v["id"]
        if vid not in bviews:
            counts["views_added"] += 1
            changes.append({"kind": "view", "target": vid, "action": "added", "detail": f"Added view '{v['title']}' ({vid})"})
        elif bviews[vid] != v:
            counts["views_updated"] += 1
            bv = bviews[vid]
            bv_no_h = {k: val for k, val in bv.items() if k != "hidden"}
            v_no_h = {k: val for k, val in v.items() if k != "hidden"}
            if bv_no_h == v_no_h and bool(bv.get("hidden")) != bool(v.get("hidden")):
                is_hid = bool(v.get("hidden"))
                changes.append({
                    "kind": "view",
                    "target": vid,
                    "action": "hidden" if is_hid else "restored",
                    "detail": f"{'Hid' if is_hid else 'Restored'} view '{v['title']}'",
                })
                continue
            changes.append({"kind": "view", "target": vid, "action": "updated", "detail": f"Updated view '{v['title']}' ({vid})"})
            if bool(bv.get("hidden")) != bool(v.get("hidden")):
                is_hid = bool(v.get("hidden"))
                changes.append({
                    "kind": "view",
                    "target": vid,
                    "action": "hidden" if is_hid else "restored",
                    "detail": f"{'Hid' if is_hid else 'Restored'} view '{v['title']}'",
                })
            bds = bv.get("datasets") or {}
            ads = v.get("datasets") or {}
            for ds_name in sorted(set(bds.keys()) | set(ads.keys())):
                if ds_name not in bds:
                    counts["queries_added"] += 1
                    changes.append({"kind": "dataset", "target": f"{vid}.{ds_name}", "action": "added", "detail": f"Added dataset '{ds_name}' to view '{vid}'"})
                elif ds_name not in ads:
                    counts["queries_removed"] += 1
                    changes.append({"kind": "dataset", "target": f"{vid}.{ds_name}", "action": "removed", "detail": f"Removed dataset '{ds_name}' from view '{vid}'"})
                elif bds[ds_name] != ads[ds_name]:
                    counts["queries_updated"] += 1
                    changes.append({"kind": "dataset", "target": f"{vid}.{ds_name}", "action": "updated", "detail": f"Updated dataset '{ds_name}' on view '{vid}'"})
            b_blocks = {b["id"]: b for b in bv.get("blocks") or [] if isinstance(b, Mapping) and "id" in b}
            a_blocks = {b["id"]: b for b in v.get("blocks") or [] if isinstance(b, Mapping) and "id" in b}
            for bid in sorted(set(b_blocks.keys()) | set(a_blocks.keys())):
                if bid not in b_blocks:
                    changes.append({"kind": "block", "target": f"{vid}.{bid}", "action": "added", "detail": f"Added block '{bid}' to view '{vid}'"})
                elif bid not in a_blocks:
                    changes.append({"kind": "block", "target": f"{vid}.{bid}", "action": "removed", "detail": f"Removed block '{bid}' from view '{vid}'"})
                elif b_blocks[bid] != a_blocks[bid]:
                    bb, ab = b_blocks[bid], a_blocks[bid]
                    bb_no_h = {k: val for k, val in bb.items() if k != "hidden"}
                    ab_no_h = {k: val for k, val in ab.items() if k != "hidden"}
                    blbl = ab.get("title") or bb.get("title") or bid
                    if bb_no_h == ab_no_h and bool(bb.get("hidden")) != bool(ab.get("hidden")):
                        is_hid = bool(ab.get("hidden"))
                        changes.append({
                            "kind": "block",
                            "target": f"{vid}.{bid}",
                            "action": "hidden" if is_hid else "restored",
                            "detail": f"{'Hid' if is_hid else 'Restored'} block '{blbl}' on '{v['title']}'",
                        })
                    elif (
                        bb.get("kind") == "kpi_strip"
                        and ab.get("kind") == "kpi_strip"
                        and isinstance(bb.get("items"), list)
                        and isinstance(ab.get("items"), list)
                        and len(bb["items"]) == len(ab["items"])
                        and {k: val for k, val in bb.items() if k != "items"} == {k: val for k, val in ab.items() if k != "items"}
                        and all(
                            {k: val for k, val in bi.items() if k != "hidden"} == {k: val for k, val in ai.items() if k != "hidden"}
                            for bi, ai in zip(bb["items"], ab["items"], strict=True)
                        )
                    ):
                        for iidx, (bi, ai) in enumerate(zip(bb["items"], ab["items"], strict=True)):
                            if bool(bi.get("hidden")) != bool(ai.get("hidden")):
                                is_hid = bool(ai.get("hidden"))
                                klbl = ai.get("label") or bi.get("label") or ai.get("field") or f"KPI {iidx + 1}"
                                changes.append({
                                    "kind": "block_kpi",
                                    "target": f"{vid}.{bid}.{iidx}",
                                    "action": "hidden" if is_hid else "restored",
                                    "detail": f"{'Hid' if is_hid else 'Restored'} KPI '{klbl}' on '{v['title']}'",
                                })
                    else:
                        bk, ak = bb.get("kind"), ab.get("kind")
                        kind_note = f" ({bk} -> {ak})" if bk and ak and bk != ak else ""
                        changes.append({"kind": "block", "target": f"{vid}.{bid}", "action": "updated", "detail": f"Updated block '{bid}' on view '{vid}'{kind_note}"})
            if (bv.get("local_controls") or []) != (v.get("local_controls") or []):
                changes.append({"kind": "local_controls", "target": vid, "action": "updated", "detail": f"Updated local_controls on view '{vid}'"})
    for v in bviews_list:
        if v["id"] not in aviews:
            counts["views_removed"] += 1
            changes.append({"kind": "view", "target": v["id"], "action": "removed", "detail": f"Removed view '{v['title']}' ({v['id']})"})
    common_before = [v["id"] for v in bviews_list if v["id"] in aviews]
    common_after = [v["id"] for v in aviews_list if v["id"] in bviews]
    if common_before != common_after:
        counts["other"] += 1
        changes.append({"kind": "view", "target": "views", "action": "reordered", "detail": "Reordered views"})

    # Outputs diff
    bouts = {o["id"]: o for o in before.get("outputs") or []}
    aouts = {o["id"]: o for o in after.get("outputs") or []}
    for oid in sorted(set(bouts.keys()) | set(aouts.keys())):
        if oid not in bouts:
            counts["other"] += 1
            changes.append({"kind": "output", "target": oid, "action": "added", "detail": f"Added output '{oid}'"})
        elif oid not in aouts:
            counts["other"] += 1
            changes.append({"kind": "output", "target": oid, "action": "removed", "detail": f"Removed output '{oid}'"})
        elif bouts[oid] != aouts[oid]:
            counts["other"] += 1
            changes.append({"kind": "output", "target": oid, "action": "updated", "detail": f"Updated output '{oid}'"})

    # Workflows diff
    bwfs = {w["id"]: w for w in before.get("workflows") or []}
    awfs = {w["id"]: w for w in after.get("workflows") or []}
    for wid in sorted(set(bwfs.keys()) | set(awfs.keys())):
        if wid not in bwfs:
            counts["workflows_added"] += 1
            changes.append({"kind": "workflow", "target": wid, "action": "added", "detail": f"Added workflow '{awfs[wid]['title']}' ({wid})"})
        elif wid not in awfs:
            counts["workflows_removed"] += 1
            changes.append({"kind": "workflow", "target": wid, "action": "removed", "detail": f"Removed workflow '{bwfs[wid]['title']}' ({wid})"})
        elif bwfs[wid] != awfs[wid]:
            counts["workflows_updated"] += 1
            changes.append({"kind": "workflow", "target": wid, "action": "updated", "detail": f"Updated workflow '{awfs[wid]['title']}' ({wid})"})

    # Scenarios diff
    bscens = {s["id"]: s for s in before.get("scenarios") or []}
    ascens = {s["id"]: s for s in after.get("scenarios") or []}
    for sid in sorted(set(bscens.keys()) | set(ascens.keys())):
        if sid not in bscens:
            counts["other"] += 1
            changes.append({"kind": "scenario", "target": sid, "action": "added", "detail": f"Added scenario '{ascens[sid]['title']}' ({sid})"})
        elif sid not in ascens:
            counts["other"] += 1
            changes.append({"kind": "scenario", "target": sid, "action": "removed", "detail": f"Removed scenario '{bscens[sid]['title']}' ({sid})"})
        elif bscens[sid] != ascens[sid]:
            counts["other"] += 1
            changes.append({"kind": "scenario", "target": sid, "action": "updated", "detail": f"Updated scenario '{ascens[sid]['title']}' ({sid})"})

    summary_parts: list[str] = []
    if counts["views_added"]:
        summary_parts.append(f"+{counts['views_added']} {'view' if counts['views_added'] == 1 else 'views'}")
    if counts["views_updated"]:
        summary_parts.append(f"~{counts['views_updated']} {'view' if counts['views_updated'] == 1 else 'views'}")
    if counts["views_removed"]:
        summary_parts.append(f"-{counts['views_removed']} {'view' if counts['views_removed'] == 1 else 'views'}")
    if counts["queries_added"]:
        summary_parts.append(f"+{counts['queries_added']} {'query' if counts['queries_added'] == 1 else 'queries'}")
    if counts["queries_updated"]:
        summary_parts.append(f"~{counts['queries_updated']} {'query' if counts['queries_updated'] == 1 else 'queries'}")
    if counts["queries_removed"]:
        summary_parts.append(f"-{counts['queries_removed']} {'query' if counts['queries_removed'] == 1 else 'queries'}")
    if counts["workflows_added"]:
        summary_parts.append(f"+{counts['workflows_added']} {'workflow' if counts['workflows_added'] == 1 else 'workflows'}")
    if counts["workflows_updated"]:
        summary_parts.append(f"~{counts['workflows_updated']} {'workflow' if counts['workflows_updated'] == 1 else 'workflows'}")
    if counts["workflows_removed"]:
        summary_parts.append(f"-{counts['workflows_removed']} {'workflow' if counts['workflows_removed'] == 1 else 'workflows'}")
    if counts["other"]:
        summary_parts.append(f"{counts['other']} config/meta {'change' if counts['other'] == 1 else 'changes'}")

    return {
        "changed": bool(changes),
        "summary": ", ".join(summary_parts) if summary_parts else "No changes",
        "changes": changes,
    }


def resolve_params(
    spec: Mapping[str, Any],
    provided_params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge caller-supplied params over spec.params defaults with strict type checks."""
    if provided_params is None:
        supplied: dict[str, Any] = {}
    elif isinstance(provided_params, Mapping):
        supplied = dict(provided_params)
    else:
        raise PackageError("params must be an object mapping parameter names to values")

    declared = {p["name"]: p for p in spec.get("params", [])}
    unknown = sorted(set(supplied.keys()) - set(declared.keys()))
    if unknown:
        raise PackageError(f"Unknown parameter(s): {', '.join(unknown)}")

    resolved: dict[str, Any] = {}
    for p in spec.get("params", []):
        name = p["name"]
        if name in supplied:
            resolved[name] = validate_param_value(name, p["type"], supplied[name])
        else:
            resolved[name] = deepcopy(p.get("default"))
    return resolved


def all_spec_queries(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return all package-level queries and per-view datasets in a Package v2 spec."""
    items: list[dict[str, Any]] = []
    for qname, qdef in (spec.get("queries") or {}).items():
        items.append({
            "name": qname,
            "view_id": None,
            "sql": qdef["sql"],
            "defaults": deepcopy(qdef.get("defaults") or {}),
        })
    for view in spec.get("views") or []:
        vid = view.get("id")
        for ds_name, ds_def in (view.get("datasets") or {}).items():
            items.append({
                "name": ds_name,
                "view_id": vid,
                "sql": ds_def["sql"],
                "defaults": deepcopy(ds_def.get("defaults") or {}),
            })
    return items


def build_dataset_bindings(
    spec: Mapping[str, Any],
    datasets: Mapping[str, Mapping[str, Any]],
    resolved_params: Mapping[str, Any],
    provided_params: Mapping[str, Any] | None = None,
    *,
    sql_validator: Callable[[str], Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build exact per-dataset/query parameter dicts matching each SQL statement's placeholders."""
    del spec  # Reserved for caller symmetry with build_query_bindings.
    validator = sql_validator or _default_sql_validator
    supplied_keys = set(provided_params.keys()) if isinstance(provided_params, Mapping) else set()
    bindings: dict[str, dict[str, Any]] = {}
    for qname, qdef in datasets.items():
        validated = validator(qdef["sql"])
        q_defaults = qdef.get("defaults") or {}
        bound: dict[str, Any] = {}
        for pname in validated.parameters:
            if pname in supplied_keys:
                bound[pname] = resolved_params[pname]
            elif pname in resolved_params and resolved_params[pname] is not None:
                bound[pname] = resolved_params[pname]
            elif pname in q_defaults:
                bound[pname] = deepcopy(q_defaults[pname])
            elif pname in resolved_params:
                bound[pname] = None
            else:
                raise PackageError(f"Query '{qname}' references undeclared parameter '{pname}'")
        bindings[qname] = bound
    return bindings


def build_query_bindings(
    spec: Mapping[str, Any],
    resolved_params: Mapping[str, Any],
    provided_params: Mapping[str, Any] | None = None,
    *,
    sql_validator: Callable[[str], Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build exact per-query parameter dicts matching each query's SQL placeholders."""
    return build_dataset_bindings(
        spec,
        spec.get("queries", {}),
        resolved_params,
        provided_params,
        sql_validator=sql_validator,
    )


MAX_SYNTHESIZED_WHEN_TO_USE_CHARS = 220
_BASE_ROUTING_LABELS: dict[str, str] = {
    "sales_analytics@v1": "Sales Analytics",
    "sales_forecast@v1": "Sales Forecast",
}


def _truncate_routing_text(text: str, max_chars: int = MAX_SYNTHESIZED_WHEN_TO_USE_CHARS) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_chars:
        return cleaned
    cutoff = cleaned[: max_chars - 3].rstrip(" ,;—-:")
    space_idx = cutoff.rfind(" ")
    if space_idx >= max_chars // 2:
        cutoff = cutoff[:space_idx].rstrip(" ,;—-:")
    return f"{cutoff}..."


def synthesize_when_to_use(spec: Mapping[str, Any], *, is_workspace_default: bool = False) -> str:
    """Return explicit spec['when_to_use'] or deterministically synthesize a <=220-char routing summary."""
    explicit = spec.get("when_to_use")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    extends = spec.get("extends") if isinstance(spec.get("extends"), str) and spec.get("extends") else None
    parent = spec.get("parent") if isinstance(spec.get("parent"), str) and spec.get("parent") else None
    if extends:
        base_label = _BASE_ROUTING_LABELS.get(extends, extends.split("@", 1)[0].replace("_", " "))
        lineage = f"{base_label} fork (from {parent})" if parent and parent != extends else f"{base_label} fork"
    elif parent:
        if parent in _BASE_ROUTING_LABELS:
            lineage = f"{_BASE_ROUTING_LABELS[parent]} fork"
        else:
            lineage = f"fork of {parent}"
    else:
        lineage = "workspace package"

    lead = f"Workspace default {lineage}" if is_workspace_default else f"Custom {lineage}"
    traits: list[str] = []

    cfg = spec.get("config")
    if isinstance(cfg, Mapping) and cfg:
        cfg_bits: list[str] = []
        pacing_cfg = cfg.get("pacing") if isinstance(cfg.get("pacing"), Mapping) else {}
        scope_cfg = cfg.get("scope") if isinstance(cfg.get("scope"), Mapping) else {}
        cov_cfg = cfg.get("coverage") if isinstance(cfg.get("coverage"), Mapping) else {}

        curve_cfg = pacing_cfg.get("curve") if isinstance(pacing_cfg.get("curve"), Mapping) else (
            cfg.get("pacing_curve") if isinstance(cfg.get("pacing_curve"), Mapping) else None
        )
        if isinstance(curve_cfg, Mapping) and curve_cfg.get("type") not in (None, "linear"):
            ctype = curve_cfg.get("type")
            if ctype == "monthly_weights" and isinstance(curve_cfg.get("weights"), list):
                tag = "/".join(
                    str(int(w)) if isinstance(w, (int, float)) and float(w).is_integer() else str(w)
                    for w in curve_cfg["weights"][:3]
                )
                cfg_bits.append(f"{tag} pacing")
            elif ctype == "business_days":
                cfg_bits.append("business-day pacing")
            elif ctype == "historical_empirical":
                cfg_bits.append(f"trailing {curve_cfg.get('lookback_quarters', 4)}Q pacing")
            else:
                cfg_bits.append(f"{ctype} pacing")

        excl = scope_cfg.get("exclude_deal_types") if scope_cfg.get("exclude_deal_types") is not None else cfg.get("exclude_deal_types")
        if isinstance(excl, list) and excl:
            shown_excl = ", ".join(str(x) for x in excl[:2])
            if len(excl) > 2:
                shown_excl += f" +{len(excl) - 2}"
            cfg_bits.append(f"excludes {shown_excl}")
        elif isinstance(excl, str) and excl.strip():
            cfg_bits.append(f"excludes {excl.strip()}")

        min_amt = scope_cfg.get("min_deal_amount") if scope_cfg.get("min_deal_amount") is not None else cfg.get("min_deal_amount")
        if isinstance(min_amt, (int, float)) and not isinstance(min_amt, bool) and min_amt > 0:
            amt_txt = f"${int(min_amt):,}" if float(min_amt).is_integer() else f"${min_amt:,.2f}"
            cfg_bits.append(f"deals >= {amt_txt}")

        cmp_val = cov_cfg.get("compare") if cov_cfg.get("compare") is not None else cfg.get("compare")
        if isinstance(cmp_val, str) and cmp_val.strip():
            cfg_bits.append(f"compare={cmp_val.strip()}")

        gp_val = pacing_cfg.get("goal_pacing") if "goal_pacing" in pacing_cfg else cfg.get("goal_pacing")
        if isinstance(gp_val, bool):
            cfg_bits.append(f"goal_pacing={'on' if gp_val else 'off'}")
        elif isinstance(gp_val, str) and gp_val.strip():
            cfg_bits.append(f"goal_pacing={gp_val.strip()}")

        if not cfg_bits:
            extra_keys = ", ".join(sorted(str(k) for k in cfg.keys())[:2])
            cfg_bits.append(f"config: {extra_keys}")
        traits.append(", ".join(cfg_bits))

    raw_views = spec.get("views")
    if isinstance(raw_views, Sequence) and not isinstance(raw_views, (str, bytes)):
        v_titles = [
            str(v.get("title") or v.get("id")).strip()
            for v in raw_views
            if isinstance(v, Mapping) and (v.get("title") or v.get("id"))
        ]
        v_titles = [t for t in v_titles if t]
        if v_titles:
            shown_views = ", ".join(v_titles[:3])
            if len(v_titles) > 3:
                shown_views += f" (+{len(v_titles) - 3})"
            traits.append(f"views: {shown_views}")

    raw_scens = spec.get("scenarios")
    if isinstance(raw_scens, Sequence) and not isinstance(raw_scens, (str, bytes)):
        s_names = [
            str(s.get("title") or s.get("id")).strip()
            for s in raw_scens
            if isinstance(s, Mapping) and (s.get("title") or s.get("id"))
        ]
        s_names = [s for s in s_names if s]
        if s_names:
            traits.append(f"scenarios: {', '.join(s_names[:2])}")

    raw_wfs = spec.get("workflows")
    if isinstance(raw_wfs, Sequence) and not isinstance(raw_wfs, (str, bytes)):
        w_names = [
            str(w.get("title") or w.get("id")).strip()
            for w in raw_wfs
            if isinstance(w, Mapping) and (w.get("title") or w.get("id"))
        ]
        w_names = [w for w in w_names if w]
        if w_names:
            traits.append(f"workflows: {', '.join(w_names[:2])}")

    if traits:
        text = f"{lead} — {'; '.join(traits)}."
    else:
        summary = spec.get("summary")
        if isinstance(summary, str) and summary.strip():
            summary_clean = summary.strip().rstrip(".")
            text = f"{lead} — {summary_clean}."
        else:
            text = f"{lead}."
    return _truncate_routing_text(text, MAX_SYNTHESIZED_WHEN_TO_USE_CHARS)


def _legacy_package_v2_context(definition: Mapping[str, Any]) -> dict[str, Any]:
    """Build pre-Wave-5 4-line context document for backwards-compatible stored versions."""
    slug = definition["package"]
    version = definition["version"]
    parent = definition["parent"]
    citation = f"{slug}@{version}"
    ctx: dict[str, Any] = {
        "package": slug,
        "version": version,
        "parent": parent,
        "citation": citation,
        "title": definition["title"],
        "summary": definition["summary"],
        "views": [{"id": v["id"], "title": v["title"]} for v in definition["views"]],
        "starter_metrics": list(definition["starter_metrics"]),
        "save_note": definition.get("save_note"),
        "reading_guidance": [
            "Render the governed Package v2 Trusted-Frame App; quote returned numbers and citations without recomputing.",
            "All SQL queries execute read-only over tenant-scoped forkops_query views; source systems are never mutated.",
            "Disclose returned as_of date, source freshness, demo history, and any unavailable or truncated rows.",
            f"Cite {citation} (forked from {parent}); never substitute official results for a custom fork.",
        ],
    }
    # Preserve byte-for-byte backwards compatibility with ForkOps 13/14 stored context rows:
    # only append ForkOps 15 optional metadata keys when present on the definition.
    if definition.get("when_to_use"):
        ctx["when_to_use"] = definition["when_to_use"]
    if definition.get("outputs"):
        ctx["outputs"] = [
            {"id": o["id"], "title": o["title"], "source_type": o["source_type"], "source_ref": o["source_ref"]}
            for o in definition["outputs"]
        ]
    if definition.get("workflows"):
        ctx["workflows"] = [
            {"id": w["id"], "title": w["title"], "description": w["description"], "allowed_roles": list(w["allowed_roles"])}
            for w in definition["workflows"]
        ]
    return ctx


def package_v2_context(definition: Mapping[str, Any]) -> dict[str, Any]:
    """Build canonical context document for a Package v2 version."""
    ctx = _legacy_package_v2_context(definition)
    slug = definition["package"]
    guidance = list(ctx["reading_guidance"])

    extends = definition.get("extends")
    if extends:
        if extends == "sales_analytics@v1":
            guidance.append(
                "Run via run_package(package=...) so inherited Sales Analytics base views and custom views render in one frame."
            )
        else:
            guidance.append(
                f"Extends {extends}; run via run_package(package='{slug}') to combine governed base-engine outputs and custom views."
            )

    cfg = definition.get("config")
    if isinstance(cfg, Mapping) and cfg:
        cfg_keys = ", ".join(sorted(str(k) for k in cfg.keys()))
        guidance.append(
            f"Pinned config overrides ({cfg_keys}) apply server-side; disclose active exclusions, thresholds, or comparison settings."
        )

    if any(isinstance(v, Mapping) and v.get("mode") == "blocks" for v in (definition.get("views") or [])):
        guidance.append(
            "Declarative block views bind to server-executed SQL datasets and local_controls; never recompute block aggregations."
        )

    scenarios = definition.get("scenarios")
    if isinstance(scenarios, list) and scenarios:
        scen_ids = ", ".join(str(s["id"]) for s in scenarios if isinstance(s, Mapping) and "id" in s)
        guidance.append(
            f"Named scenarios ({scen_ids}) can be evaluated via run_package(package='{slug}', scenario=...) without mutating saved defaults."
        )

    workflows = definition.get("workflows")
    if isinstance(workflows, list) and workflows:
        wf_ids = ", ".join(str(w["id"]) for w in workflows if isinstance(w, Mapping) and "id" in w)
        guidance.append(
            f"Execute versioned workflows ({wf_ids}) via run_workflow(package='{slug}', workflow=...) over governed datasets."
        )

    ctx["reading_guidance"] = guidance
    return ctx


@dataclass(frozen=True)
class PackageV2:
    name: str
    version: str
    parent: str
    definition: dict[str, Any]
    context: dict[str, Any]
    definition_yaml: str
    context_yaml: str
    schema_version: int = SCHEMA_VERSION
    template: str = "package_v2"

    @property
    def citation(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def title(self) -> str:
        return self.definition["title"]

    @property
    def summary(self) -> str:
        return self.definition["summary"]

    @property
    def when_to_use(self) -> str | None:
        return self.definition.get("when_to_use")

    @property
    def save_note(self) -> str | None:
        return self.definition.get("save_note")

    @property
    def extends(self) -> str | None:
        return self.definition.get("extends")

    @property
    def base_views(self) -> dict[str, Any] | None:
        raw = self.definition.get("base_views")
        return deepcopy(raw) if raw is not None else None

    @property
    def theme(self) -> dict[str, Any] | None:
        raw = self.definition.get("theme")
        return deepcopy(raw) if raw is not None else None

    @property
    def config(self) -> dict[str, Any] | None:
        raw = self.definition.get("config")
        return deepcopy(raw) if raw is not None else None

    @property
    def outputs(self) -> list[dict[str, Any]]:
        return deepcopy(self.definition.get("outputs") or [])

    @property
    def workflows(self) -> list[dict[str, Any]]:
        return deepcopy(self.definition.get("workflows") or [])

    @property
    def scenarios(self) -> list[dict[str, Any]]:
        return deepcopy(self.definition.get("scenarios") or [])

    @property
    def rules(self) -> list[dict[str, Any]]:
        return deepcopy(self.definition.get("rules") or [])

    @property
    def slots(self) -> dict[str, str]:
        return deepcopy(self.definition.get("slots") or {})

    @property
    def spec(self) -> dict[str, Any]:
        return {
            field: deepcopy(self.definition.get(field))
            for field in SPEC_FIELDS
            if field not in ("rules", "slots") or field in self.definition
        }

    def view_summaries(self) -> list[dict[str, str]]:
        return [{"id": v["id"], "title": v["title"]} for v in self.definition["views"]]

    def workflow_summaries(self) -> list[dict[str, Any]]:
        return [
            {
                "id": w["id"],
                "title": w["title"],
                "description": w["description"],
                "allowed_roles": list(w["allowed_roles"]),
                "output_format": w["output_format"],
            }
            for w in self.definition.get("workflows") or []
        ]

    def short_context(self, *, as_of: str | None = None, preview: bool = False) -> dict[str, Any]:
        snapshot_note = (
            f"Unsaved Package v2 preview as of {as_of or 'current synced data'}; not persisted."
            if preview
            else f"Live Package v2 run as of {as_of}; computed from current synced workspace data."
            if as_of
            else "Immutable Package v2 specification stored in this workspace."
        )
        return {
            "version": "preview@v0" if preview else self.citation,
            "package": "preview" if preview else self.name,
            "scope": "all",
            "scope_note": "Governed starter metrics and read-only forkops_query SQL views rendered inside a sandboxed MCP App.",
            "team_note": "Authorized workspace only; tenant isolation enforced by forkops_package_reader views.",
            "snapshot_note": snapshot_note,
            "freshness_note": "Disclose returned source freshness; running a package never triggers a CRM sync.",
            "guidance": list(self.context["reading_guidance"]),
        }


def _clean_save_note(note: Any) -> str | None:
    if note is None:
        return None
    if not isinstance(note, str):
        raise PackageError("save note must be a string")
    cleaned = note.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_SAVE_NOTE_CHARS:
        raise PackageError(f"save note must be at most {MAX_SAVE_NOTE_CHARS} characters")
    if _has_disallowed_control(cleaned, allow_newlines=True):
        raise PackageError("save note contains disallowed control characters")
    return cleaned


def create_package_v2(
    name: str,
    version: str,
    spec: Mapping[str, Any],
    *,
    note: str | None = None,
    sql_validator: Callable[[str], Any] | None = None,
) -> PackageV2:
    """Validate and construct a canonical PackageV2 ready for immutable persistence."""
    slug = validate_fork_name(name)
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise PackageError("Workspace versions must use v1, v2, and so on")
    canonical_spec = validate_spec(spec, sql_validator=sql_validator)
    save_note = _clean_save_note(note)

    definition: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "package": slug,
        "version": version,
        "parent": canonical_spec["parent"],
        "title": canonical_spec["title"],
        "summary": canonical_spec["summary"],
        "pipeline": canonical_spec["pipeline"],
        "params": canonical_spec["params"],
        "starter_metrics": canonical_spec["starter_metrics"],
        "queries": canonical_spec["queries"],
        "views": canonical_spec["views"],
        "save_note": save_note,
    }
    for opt_field in OPTIONAL_SPEC_FIELDS:
        if canonical_spec.get(opt_field) is not None:
            definition[opt_field] = canonical_spec[opt_field]
    # Detach shared structures so safe_dump never produces YAML anchors/aliases.
    definition = json.loads(json.dumps(definition, allow_nan=False))
    context = json.loads(json.dumps(package_v2_context(definition), allow_nan=False))

    # Escape non-ASCII so YAML 1.1 line separators (\u2028, \u2029, \u0085) round-trip losslessly.
    definition_yaml = yaml.safe_dump(definition, sort_keys=False, allow_unicode=False, width=100_000)
    if len(definition_yaml.encode("utf-8")) > MAX_SPEC_BYTES:
        # Compact ASCII JSON is valid YAML 1.2 and avoids YAML formatting expansion near the 512 KiB boundary.
        definition_yaml = json.dumps(definition, sort_keys=False, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(definition_yaml.encode("utf-8")) > MAX_SPEC_BYTES:
        raise PackageError(f"Package definition exceeds the {MAX_SPEC_BYTES // 1024} KiB limit")

    context_yaml = yaml.safe_dump(context, sort_keys=False, allow_unicode=False, width=100_000)
    if len(context_yaml.encode("utf-8")) > MAX_CONTEXT_BYTES:
        raise PackageError(f"Package context exceeds the {MAX_CONTEXT_BYTES // 1024} KiB limit")

    # Assert canonical round-trip before persisting immutable workspace_package_versions rows.
    parsed = parse_package_v2(definition_yaml, context_yaml, sql_validator=sql_validator)
    if parsed.definition != definition or parsed.context != context:
        raise PackageError("Package v2 serialization failed canonical round-trip verification")
    return parsed


class _StrictYamlLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys and keeps ISO dates as strings."""

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise PackageError("Stored Package v2 YAML mapping keys must be unique strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


_StrictYamlLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise PackageError("Stored Package v2 YAML mapping keys must be unique strings")
        result[key] = value
    return result


def _load_strict_yaml(text: str, *, label: str, max_bytes: int) -> dict[str, Any]:
    if not isinstance(text, str):
        raise PackageError(f"Stored Package v2 {label} YAML must be a string")
    try:
        encoded = text.encode("utf-8")
    except UnicodeError:
        raise PackageError(f"Stored Package v2 {label} YAML contains invalid Unicode") from None
    if not 0 < len(encoded) <= max_bytes:
        raise PackageError(f"Stored Package v2 {label} YAML is empty or exceeds {max_bytes // 1024} KiB")
    # Compact JSON (valid YAML 1.2) is used for the near-512 KiB fallback; parse it via
    # json.loads first so UTF-16 surrogate escapes (\ud83d\ude80) round-trip losslessly.
    if text.lstrip().startswith("{"):
        try:
            parsed_json = json.loads(text, object_pairs_hook=_unique_json_pairs)
        except PackageError:
            raise
        except (json.JSONDecodeError, RecursionError, ValueError):
            parsed_json = None
        if isinstance(parsed_json, dict):
            return parsed_json
    try:
        for token in yaml.scan(text):
            if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)):
                raise PackageError("Stored Package v2 YAML aliases, anchors, and explicit tags are not supported")
        parsed = yaml.load(text, Loader=_StrictYamlLoader)
    except PackageError:
        raise
    except (yaml.YAMLError, RecursionError, ValueError):
        raise PackageError(f"Stored Package v2 {label} YAML is invalid") from None
    if not isinstance(parsed, dict):
        raise PackageError(f"Stored Package v2 {label} YAML must be a mapping")
    return parsed


def parse_package_v2(
    definition_yaml: str,
    context_yaml: str,
    *,
    sql_validator: Callable[[str], Any] | None = None,
) -> PackageV2:
    """Parse and validate a stored Package v2 definition and context document pair."""
    definition = _load_strict_yaml(definition_yaml, label="definition", max_bytes=MAX_SPEC_BYTES)
    context = _load_strict_yaml(context_yaml, label="context", max_bytes=MAX_CONTEXT_BYTES)
    def_keys = set(definition.keys())
    if not REQUIRED_DEFINITION_FIELD_SET <= def_keys or not def_keys <= DEFINITION_FIELD_SET:
        raise PackageError("Stored Package v2 definition has invalid fields")

    name = definition.get("package")
    version = definition.get("version")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name in OFFICIAL_RESERVED_NAMES:
        raise PackageError("Stored Package v2 name is invalid")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise PackageError("Stored Package v2 version is invalid")

    raw_spec = {field: definition[field] for field in SPEC_FIELDS if field in definition}
    canonical_spec = validate_spec(raw_spec, sql_validator=sql_validator)
    save_note = _clean_save_note(definition.get("save_note"))
    expected_def: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "package": name,
        "version": version,
        "parent": canonical_spec["parent"],
        "title": canonical_spec["title"],
        "summary": canonical_spec["summary"],
        "pipeline": canonical_spec["pipeline"],
        "params": canonical_spec["params"],
        "starter_metrics": canonical_spec["starter_metrics"],
        "queries": canonical_spec["queries"],
        "views": canonical_spec["views"],
        "save_note": save_note,
    }
    for opt_field in OPTIONAL_SPEC_FIELDS:
        if canonical_spec.get(opt_field) is not None:
            expected_def[opt_field] = canonical_spec[opt_field]
    if definition != expected_def:
        raise PackageError("Stored Package v2 definition is not canonical")
    if context != package_v2_context(definition) and context != _legacy_package_v2_context(definition):
        raise PackageError("Stored Package v2 context does not match definition")

    return PackageV2(
        name=name,
        version=version,
        parent=canonical_spec["parent"],
        definition=definition,
        context=context,
        definition_yaml=definition_yaml,
        context_yaml=context_yaml,
    )


REVENUE_PULSE_CONFIG_KEYS: tuple[str, ...] = (
    "compare",
    "goal_pacing",
    "exclude_deal_types",
    "min_deal_amount",
    "coverage_green",
    "coverage_amber",
    "flat_base_tabs",
)


def authoring_schema_reference() -> dict[str, Any]:
    """Single-source-of-truth Package v2 authoring schema derived directly from live validators."""
    blocks_by_kind: dict[str, dict[str, Any]] = {}
    for kind in sorted(BLOCK_KINDS):
        blocks_by_kind[kind] = {
            "required": list(BLOCK_KIND_REQUIRED[kind]),
            "fields": sorted(BLOCK_KIND_FIELDS[kind]),
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "spec_fields": list(SPEC_FIELDS),
        "view": {
            "fields": sorted(VIEW_FIELD_SET),
            "modes": sorted(VIEW_MODES),
            "dataset_fields": sorted(DATASET_FIELD_SET),
            "query_fields": sorted(QUERY_FIELD_SET),
        },
        "params": {
            "fields": sorted(PARAM_FIELD_SET),
            "types": sorted(PARAM_TYPES),
            "scopes": sorted(PARAM_SCOPES),
            "period_example": "FY27 Q4",
        },
        "local_controls": {
            "fields": sorted(LOCAL_CONTROL_FIELD_SET),
            "types": sorted(LOCAL_CONTROL_TYPES),
            "option_fields": sorted(LOCAL_CONTROL_OPTION_FIELD_SET),
            "binding_syntax": "$control.<control_id>",
        },
        "blocks": {
            "common_fields": sorted(COMMON_BLOCK_FIELDS),
            "collapsible_note": "Set collapsible: true (and optional default_collapsed: true) on any block for a built-in furl/unfurl toggle.",
            "cross_filter_shape": {"field": "<column_name>"},
            "filter_by_shape": ["<column_name>"],
            "kinds": blocks_by_kind,
            "kpi_item_fields": sorted(KPI_ITEM_FIELD_SET),
            "table_column_fields": sorted(TABLE_COLUMN_FIELD_SET),
            "table_align": sorted(TABLE_ALIGN_VALUES),
            "table_summary_row_shape": {
                "<column_field>": "<precomputed scalar (string, finite number, or null); NOT a boolean>"
            },
            "reference_line_shape": {"value": "<finite number>", "label?": "<string>"},
            "callout_template_syntax": "{{col}} or {{dataset.col}} or {{dataset[0].col|format}}",
        },
        "reserved_official_names": sorted(OFFICIAL_RESERVED_NAMES),
        "enums": {
            "block_and_kpi_formats": sorted(KPI_FORMATS),
            "table_formats": sorted(TABLE_FORMATS),
            "callout_formats": sorted(CALLOUT_FORMATS),
            "tones": sorted(TONE_VALUES),
            "color_map_tokens": sorted(COLOR_MAP_TOKENS),
            "color_scales": sorted(COLOR_SCALE_VALUES),
            "distribution_modes": sorted(DISTRIBUTION_MODES),
            "dumbbell_sorts": sorted(DUMBBELL_SORTS),
            "chart_sorts": sorted(CHART_SORTS),
            "table_sort_dirs": sorted(TABLE_SORT_DIRS),
            "block_densities": sorted(BLOCK_DENSITIES),
            "block_displays": sorted(BLOCK_DISPLAYS),
            "number_formats": sorted(NUMBER_FORMATS),
            "block_variants": sorted(BLOCK_VARIANTS),
            "bar_orientations": sorted(BAR_ORIENTATIONS),
            "bar_stack": [True, False, *sorted(BAR_STACK_STRINGS)],
            "geo_maps": list(GEO_MAP_IDS),
            "geo_layouts": sorted(GEO_MAP_LAYOUTS),
            "native_cards": sorted(NATIVE_CARDS),
            "native_kpi_ids": list(BASE_KPI_IDS),
            "native_card_displays": sorted(NATIVE_CARD_DISPLAYS),
            "native_card_layouts": sorted(NATIVE_CARD_LAYOUTS),
            "base_datasets": sorted(BASE_DATASET_IDS),
            "starter_metrics": list(STARTER_METRICS),
            "extends": sorted(e.citation for e in list_base_engines()),
        },
        "outputs": {
            "fields": sorted(OUTPUT_FIELD_SET),
            "source_types": sorted(OUTPUT_SOURCE_TYPES),
            "note": "No format key on outputs; source_ref names a package.queries key or starter_metric.",
        },
        "workflows": {
            "fields": sorted(WORKFLOW_FIELD_SET),
            "allowed_roles": sorted(WORKFLOW_ROLES),
            "output_formats": sorted(WORKFLOW_OUTPUT_FORMATS),
        },
        "scenarios": {
            "fields": sorted(SCENARIO_FIELD_SET),
        },
        "base_views_fields": sorted(BASE_VIEWS_FIELD_SET),
        "theme_fields": sorted(THEME_FIELD_SET),
        "sales_analytics_config_keys": list(REVENUE_PULSE_CONFIG_KEYS),
        "config_sql_hooks": {
            "pacing.curve": (
                "{\"type\":\"sql_query\",\"query_ref\":\"<spec.queries key>\",\"label?\":\"<str>\"} — "
                "query returns (day|day_index, cum_pct|cum_fraction) or 3 rows of (month_index, weight)"
            ),
            "coverage.stage_weights_query": (
                "\"<spec.queries key>\" — query returns (stage_id|stage_label|stage, weight)"
            ),
            "scope.deal_filter_query": (
                "\"<spec.queries key>\" — query returns (hubspot_id|deal_hubspot_id); "
                "also supported as top-level deal_filter_query on sales_forecast@v1"
            ),
            "custom_play_queries": (
                "[\"<spec.queries key>\", ...] on sales_forecast@v1 — each query returns "
                "(play_key|play_id, headline, dollar_impact, recommended_action, category?, severity?, owner_email?, hubspot_id?, inspection_question?)"
            ),
        },
        "patch_ops": {op: PATCH_OP_SHAPES[op] for op in sorted(PATCH_OPS)},
        "limits": {
            "max_views": MAX_VIEWS,
            "max_queries": MAX_QUERIES,
            "max_view_datasets": MAX_VIEW_DATASETS,
            "max_blocks_per_view": MAX_BLOCKS_PER_VIEW,
            "max_local_controls": MAX_LOCAL_CONTROLS,
            "max_outputs": MAX_OUTPUTS,
            "max_params": MAX_PARAMS,
            "max_patch_ops": MAX_PATCH_OPS,
        },
    }


def render_authoring_schema_markdown() -> str:
    """Render a compact, drift-proof Markdown schema reference from authoring_schema_reference()."""
    ref = authoring_schema_reference()
    enums = ref["enums"]
    lines: list[str] = [
        "### Exact Package v2 & Declarative Block Schema (Strict — Unknown Keys Rejected)",
        f"* **Top-level `spec` fields:** `{', '.join(ref['spec_fields'])}` (requires `schema_version: 2`, `title`, `summary`; official names `{', '.join(ref['reserved_official_names'])}` are reserved for both package `name` and `title` on forks).",
        f"* **View fields:** `{', '.join(ref['view']['fields'])}` | `mode`: `{', '.join(ref['view']['modes'])}`.",
        f"* **Per-view `datasets[id]` fields:** `{', '.join(ref['view']['dataset_fields'])}` (`kind: 'sql'`, `sql`, optional `defaults`; no format field on datasets).",
        f"* **`params[]` fields:** `{', '.join(ref['params']['fields'])}` | `type`: `{', '.join(ref['params']['types'])}` | `scope`: `{', '.join(ref['params']['scopes'])}` (period example: `{ref['params']['period_example']}`).",
        f"* **`local_controls[]` fields:** `{', '.join(ref['local_controls']['fields'])}` | `type`: `{', '.join(ref['local_controls']['types'])}` | `options[]`: `{', '.join(ref['local_controls']['option_fields'])}` | bind via `\"$control.<id>\"`.",
        f"* **Common block fields (all kinds):** `{', '.join(ref['blocks']['common_fields'])}` (`span`: 1–12; `collapsible?: true` and `default_collapsed?: true` add a native furl/unfurl toggle to any block; `cross_filter`: `{{\"field\":\"<col>\"}}`; `filter_by`: `[\"<col>\", ...]` list of column names, NOT a string or object).",
        "* **Per-kind block fields:**",
    ]
    for kind, info in ref["blocks"]["kinds"].items():
        req = ", ".join(info["required"])
        flds = ", ".join(info["fields"])
        lines.append(f"  * `{kind}` — required: `{req}` | kind fields: `{flds}`")
    lines.extend([
        f"* **Nested block objects:** `kpi_strip.items[]` (`{', '.join(ref['blocks']['kpi_item_fields'])}`); `table.columns[]` (`{', '.join(ref['blocks']['table_column_fields'])}`, `align`: `{', '.join(ref['blocks']['table_align'])}`); `table.summary_row` (non-empty object mapping column field names to precomputed scalar values, e.g. `{{\"dealname\":\"Total\",\"amount\":150}}` — NOT a boolean!); `callout.template` (`{ref['blocks']['callout_template_syntax']}`).",
        "* **Allowed format & enum values:**",
        f"  * Block / KPI / local_control `format`: `{', '.join(enums['block_and_kpi_formats'])}`",
        f"  * `table.columns[].format`: `{', '.join(enums['table_formats'])}`",
        f"  * `callout` `{{col|format}}`: `{', '.join(enums['callout_formats'])}`",
        f"  * `tone`: `{', '.join(enums['tones'])}` | `color_map` values: `{', '.join(enums['color_map_tokens'])}` or `#RRGGBB` (maps series/`color_col`/`group_col` values to semantic colors, e.g. `{{\"Closed won\":\"good\",\"Closed lost\":\"bad\"}}`) | `color_scale` (`heatmap`/`geo_map`): `{', '.join(enums['color_scales'])}` | `bar.orientation`: `{', '.join(enums['bar_orientations'])}` | `bar.stack`: `true, false, '100%', 'percent'`",
        f"  * `bar.target_col`: per-row bullet target column | `combo.y2_label`: right Y-axis label | `line`/`area` `reference_line`: `{{\"value\": <number>, \"label?\": \"<text>\"}}` | `distribution.mode`: `{', '.join(enums['distribution_modes'])}` (`bins`: 4–30) | `dumbbell.sort`: `{', '.join(enums['dumbbell_sorts'])}`",
        f"  * `geo_map.map`: `{', '.join(enums['geo_maps'])}` | `geo_map.layout`/`mode`: `{', '.join(enums['geo_layouts'])}` (US maps auto-include a built-in Hex toggle)",
        f"  * `native_card.card`: `{', '.join(enums['native_cards'])}` (`display`: `{', '.join(enums['native_card_displays'])}`, `layout` for paired sub-charts like `sales_trends`: `{', '.join(enums['native_card_layouts'])}`) | `native_kpi_strip.kpis`/`hidden_kpis`: `{', '.join(enums['native_kpi_ids'])}` | `starter_metrics`: `{', '.join(enums['starter_metrics'])}`",
        f"  * Built-in zero-SQL `base:<metric>` datasets (valid when `extends: 'sales_analytics@v1'` or `<metric>` in `starter_metrics`): `{', '.join(enums['base_datasets'])}` (all include `deal_ids` lineage)",
        f"  * Tier-1 visual/org/format knobs: `density`: `{', '.join(enums['block_densities'])}` | `display` (charts + `native_card`): `{', '.join(enums['block_displays'])}` | `sort` (`bar`/`funnel`/`heatmap`/`table`): `{', '.join(enums['chart_sorts'])}` (or `{{\"field\":\"<col>\",\"dir\":\"asc\"|\"desc\"}}` on `table`) | `show_values`: bool | `number_format`: `{', '.join(enums['number_formats'])}` | `variant`: `{', '.join(enums['block_variants'])}`",
        f"* **`outputs[]` fields:** `{', '.join(ref['outputs']['fields'])}` | `source_type`: `{', '.join(ref['outputs']['source_types'])}` ({ref['outputs']['note']})",
        f"* **`workflows[]` fields:** `{', '.join(ref['workflows']['fields'])}` | `output_format`: `{', '.join(ref['workflows']['output_formats'])}`",
        f"* **`scenarios[]` fields:** `{', '.join(ref['scenarios']['fields'])}` | **`base_views`:** `{', '.join(ref['base_views_fields'])}` | **`theme`:** `{', '.join(ref['theme_fields'])}`",
        f"* **Sales Analytics `config` keys:** `{', '.join(ref['sales_analytics_config_keys'])}`",
        "* **Typed SQL compute hooks in `spec.config` (must reference `spec.queries`, validated at Gate 1 & Gate 2):**",
        f"  * `pacing.curve`: {ref['config_sql_hooks']['pacing.curve']}",
        f"  * `coverage.stage_weights_query`: {ref['config_sql_hooks']['coverage.stage_weights_query']}",
        f"  * `scope.deal_filter_query`: {ref['config_sql_hooks']['scope.deal_filter_query']}",
        "* **`patch_package(package, ops, ...)` op shapes:**",
    ])
    for op_name, shape in ref["patch_ops"].items():
        lines.append(f"  * `{op_name}`: `{shape}`")
    lines.extend([
        "",
        "### Minimal Valid Declarative View Example (`patch_package` `upsert_view`)",
        "```json",
        '{"op":"upsert_view","view":{"id":"us_geo","title":"US States","mode":"blocks",',
        '  "datasets":{"by_state":{"kind":"sql","sql":"SELECT company_state_code AS state, SUM(effective_amount) AS won_rev, COUNT(*) AS deal_count, array_agg(hubspot_id) AS deal_ids FROM forkops_query.v_deals WHERE is_closed_won AND NOT is_excluded_deal_type AND company_state_code IS NOT NULL GROUP BY 1 ORDER BY 2 DESC"}},',
        '  "local_controls":[{"id":"metric","type":"segmented","label":"Metric","default":"won_rev","options":[{"value":"won_rev","label":"Won Revenue","format":"money"},{"value":"deal_count","label":"Deals","format":"count"}]}],',
        '  "blocks":[',
        '    {"id":"map","kind":"geo_map","span":7,"title":"Won Revenue by State","dataset":"by_state","map":"us_states","layout":"albers","region_col":"state","value_col":"$control.metric","tooltip_cols":["deal_count"],"deal_ids_col":"deal_ids","cross_filter":{"field":"state"}},',
        '    {"id":"tbl","kind":"table","span":5,"title":"State Breakdown","dataset":"by_state","deal_ids_col":"deal_ids","columns":[{"field":"state","label":"State"},{"field":"won_rev","label":"Won Revenue","format":"money","align":"right"},{"field":"deal_count","label":"Deals","format":"count","align":"right"}],"search":true,"page_size":15},',
        '    {"id":"note","kind":"callout","span":12,"dataset":"by_state","tone":"info","template":"Top state: {{state}} ({{won_rev|money}}, {{deal_count|count}} deals)."}',
        "  ]}}",
        "```",
    ])
    return "\n".join(lines)
