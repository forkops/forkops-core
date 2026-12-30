"""Hardened pure-Python SQL AST validator and read-only executor for forkops_query views."""

from __future__ import annotations

import difflib
import json
import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from time import perf_counter
from typing import Any
from uuid import UUID

import psycopg
from psycopg import IsolationLevel, sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.range import Range

from forkops_core.observability import connect_postgres

from .reader import QueryError, Reader

ALLOWED_SCHEMA = "forkops_query"
READER_ROLE = "forkops_package_reader"
CANONICAL_VIEW_COLUMNS: dict[str, tuple[str, ...]] = {
    "v_deals": (
        "hubspot_id", "dealname", "amount", "closedate", "createdate",
        "dealstage_id", "dealstage", "pipeline_id", "owner_id", "owner_email",
        "owner_name", "dealtype", "forecast_category", "segment",
        "primary_company_id", "company_name", "company_industry", "company_size",
        "revenue_fields", "custom_fields", "synced_at",
        "company_city", "company_state", "company_country", "company_postal_code",
        "stage_class", "is_closed_won", "is_open", "fiscal_quarter", "fiscal_month",
        "cycle_days", "canonical_amount", "effective_amount", "is_default_pipeline",
        "is_excluded_deal_type", "is_closed_lost", "stage_order", "fiscal_year",
        "created_fiscal_quarter", "age_days", "deal_size_band",
        "company_state_code", "company_country_code",
    ),
    "v_companies": (
        "hubspot_id", "name", "domain", "industry", "numberofemployees",
        "annualrevenue", "custom_fields", "synced_at",
        "city", "state", "country", "postal_code", "state_code", "country_code",
    ),
    "v_pipeline_stages": (
        "pipeline_id", "stage_id", "stage_label", "display_order",
        "stage_class", "probability", "is_default_pipeline",
    ),
    "v_deal_stage_history": (
        "hubspot_id", "dealname", "pipeline_id", "effective_amount",
        "owner_email", "owner_name", "segment", "stage_id", "stage_label",
        "display_order", "stage_class", "entered_at", "exited_at",
        "days_in_stage", "is_current_stage", "reached_closed_won",
    ),
    "v_deal_line_items": (
        "hubspot_id", "deal_hubspot_id", "dealname", "dealstage", "closedate",
        "owner_email", "product_hubspot_id", "product_name", "product_sku",
        "name", "quantity", "price", "amount", "discount",
        "hs_discount_percentage", "hs_billing_period", "custom_fields", "synced_at",
    ),
    "v_products": (
        "hubspot_id", "name", "hs_sku", "price", "hs_billing_period",
        "description", "custom_fields", "synced_at",
    ),
    "v_quotes": (
        "hubspot_id", "deal_hubspot_id", "dealname", "dealstage", "owner_email",
        "title", "status", "amount", "currency", "expiration_date",
        "created_at_hs", "custom_fields", "synced_at",
    ),
    "v_forecasts": (
        "hubspot_id", "owner_email", "owner_name", "pipeline_id",
        "period_start", "period_end", "forecast_type", "amount",
        "custom_fields", "synced_at",
    ),
    "v_deal_history": (
        "hubspot_id", "property_name", "value", "observed_at",
        "dealname", "owner_email", "pipeline_id",
    ),
    "v_snapshots": (
        "snapshot_id", "taken_at", "snapshot_date", "is_demo",
        "label", "definition_version",
    ),
    "v_snapshot_deals": (
        "snapshot_id", "taken_at", "is_demo", "label", "hubspot_id",
        "dealname", "amount", "closedate", "dealstage_id", "dealstage",
        "owner_email", "forecast_category", "segment",
        "forecast_category_captured", "segment_captured",
        "pipeline_id", "dealtype", "createdate", "primary_company_id",
        "revenue_fields", "calibrated_amount", "effective_amount",
        "is_excluded_deal_type",
    ),
    "v_goals": (
        "dimension_type", "dimension_key", "dimension_value", "period",
        "metric", "pipeline_id", "amount", "source", "observed_at", "owner_name",
    ),
    "v_package_outputs": (
        "run_id", "package_name", "package_version", "scenario_name",
        "output_id", "output_title", "row_index", "row_data", "completed_at",
    ),
    "v_forecast_hierarchy": (
        "program_slug", "program_title", "cadence", "final_due_weekday",
        "final_due_time_local", "timezone", "default_layer_offset_hours",
        "business_days_only", "primary_call_category", "node_key",
        "parent_node_key", "layer_depth", "layer_label", "node_type",
        "display_name", "owner_email", "segment_filter", "pipeline_id",
        "due_offset_hours", "is_active", "effective_from", "effective_to",
        "layer_schedules", "claude_thread_url",
    ),
    "v_forecast_cycles": (
        "program_slug", "program_title", "fiscal_period", "cycle_key",
        "cycle_label", "cycle_week_index", "final_due_at", "status",
        "locked_at", "closed_won_at_lock", "created_at",
    ),
    "v_forecast_submissions": (
        "program_slug", "fiscal_period", "cycle_key", "cycle_label",
        "cycle_week_index", "cycle_status", "node_key", "layer_depth",
        "layer_label", "node_type", "display_name", "owner_email",
        "version", "is_current", "submitted_by_email", "submitted_at",
        "due_at", "is_late", "closed_won_qtd", "commit_amount",
        "most_likely_amount", "best_case_amount", "children_rollup_commit",
        "children_rollup_most_likely", "children_rollup_best_case",
        "manager_override_delta", "source", "rationale", "deal_verdicts",
        "call_actions", "submission_kind", "field_insights",
    ),
    "v_forecast_notifications": (
        "program_slug", "fiscal_period", "cycle_key", "node_key",
        "display_name", "layer_depth", "layer_label", "recipient_email",
        "channel", "notification_kind", "trigger_source", "checkin_url",
        "status", "created_at", "dispatched_at",
    ),
    "v_deal_timeline": (
        "source_system", "external_id", "hubspot_id",
        "valid_from", "valid_to", "valid_during", "is_current",
        "recorded_at", "is_deleted", "basis",
        "dealname", "pipeline_id", "is_default_pipeline",
        "dealstage_id", "dealstage", "stage_class", "stage_order",
        "is_open", "is_closed_won", "is_closed_lost",
        "amount", "effective_amount", "closedate", "createdate",
        "fiscal_year", "fiscal_quarter", "fiscal_month",
        "owner_id", "owner_email", "owner_name",
        "dealtype", "forecast_category", "segment",
        "primary_company_id", "revenue_fields", "is_excluded_deal_type",
    ),
    "v_deals_as_of": (
        "as_of_at", "source_system", "external_id", "hubspot_id", "basis",
        "dealname", "pipeline_id", "is_default_pipeline",
        "dealstage_id", "dealstage", "stage_class", "stage_order",
        "is_open", "is_closed_won", "is_closed_lost",
        "amount", "canonical_amount", "effective_amount",
        "closedate", "createdate",
        "fiscal_year", "fiscal_quarter", "fiscal_month", "created_fiscal_quarter",
        "cycle_days", "age_days", "deal_size_band",
        "owner_id", "owner_email", "owner_name",
        "dealtype", "forecast_category", "segment", "original_source",
        "primary_company_id",
        "company_name", "company_industry", "company_size",
        "company_city", "company_state", "company_country", "company_postal_code",
        "company_state_code", "company_country_code",
        "revenue_fields", "is_excluded_deal_type",
    ),
}

CANONICAL_VIEWS: frozenset[str] = frozenset(CANONICAL_VIEW_COLUMNS.keys())

ROW_SCOPE_KEYS: frozenset[str] = frozenset({"owner_email", "segment", "pipeline_id"})

STATEMENT_TIMEOUT_MS = 3000
LOCK_TIMEOUT_MS = 500
WORK_MEM_LIMIT = "16MB"
TEMP_FILE_LIMIT = "64MB"
BATCH_DEADLINE_SECONDS = 12.0
MAX_QUERIES_PER_BATCH = 12
MAX_PACKAGE_QUERIES = 60
MAX_ROWS_PER_QUERY = 2000
MAX_COMBINED_BYTES = 2 * 1024 * 1024
MAX_SQL_LENGTH = 32_768
MAX_AST_DEPTH = 64

PARAM_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$", re.ASCII)
NAMED_PARAM_RE = re.compile(r"%\(([a-zA-Z_][a-zA-Z0-9_]{0,63})\)s", re.ASCII)
NUMBER_RE = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)
IDENT_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*", re.ASCII)
ASCII_WHITESPACE = frozenset(" \t\n\r\f\v")

# Unquoted SQL keywords that are strictly forbidden anywhere in read-only queries.
FORBIDDEN_KEYWORDS: frozenset[str] = frozenset({
    "insert", "update", "delete", "merge",
    "create", "alter", "drop", "truncate",
    "grant", "revoke", "copy", "call", "do",
    "set", "reset", "execute", "prepare", "deallocate",
    "lock", "vacuum", "analyze", "cluster", "reindex", "refresh",
    "explain", "show", "discard", "listen", "unlisten", "notify",
    "load", "checkpoint", "reassign", "declare", "move",
    "begin", "commit", "rollback", "savepoint", "release", "abort",
    "into", "returning", "tablesample", "xmltable", "json_table",
    "security", "comment", "import",
})

# Niladic SQL keywords that expose server/role/database internals.
FORBIDDEN_NILADIC_KEYWORDS: frozenset[str] = frozenset({
    "current_user", "session_user", "system_user", "current_role",
    "current_catalog", "current_schema", "user",
})

# Safe niladic SQL keywords allowed in expressions.
SAFE_NILADIC_KEYWORDS: frozenset[str] = frozenset({
    "true", "false", "null",
    "current_date", "current_time", "current_timestamp",
    "localtime", "localtimestamp",
})

# Prefix-based blocks for Postgres system, catalog, large-object, dblink, XML, upgrade, and OID/type-IO functions.
FORBIDDEN_FUNCTION_PREFIXES: tuple[str, ...] = (
    "pg_",
    "lo_",
    "dblink",
    "txid_",
    "binary_upgrade_",
    "brin_",
    "gin_",
    "gist_",
    "spgist_",
    "bt_",
    "hash_",
    "xml",
    "query_to_xml",
    "table_to_xml",
    "schema_to_xml",
    "database_to_xml",
    "cursor_to_xml",
    "to_reg",
    "regclass",
    "regproc",
    "regoper",
    "regtype",
    "regrole",
    "regnamespace",
    "regconfig",
    "regdictionary",
    "regcollation",
    "regdatabase",
    "oidin",
    "oidout",
    "oidrecv",
    "oidsend",
    "xidin",
    "xidout",
    "xidrecv",
    "xidsend",
    "xid8",
    "cidin",
    "cidout",
    "tidin",
    "tidout",
    "acl",
)

FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset({
    "set_config", "current_setting", "version",
    "current_database", "current_schema", "current_schemas",
    "current_user", "session_user", "system_user", "current_role", "current_catalog", "current_query",
    "getpgusername", "getdatabaseencoding", "mxid_age",
    "ts_stat", "ts_rewrite", "ts_debug", "ts_parse", "ts_lexize", "ts_token_type",
    "get_current_ts_config", "tsvector_update_trigger", "tsvector_update_trigger_column",
    "currtid", "currtid2", "unicode_version", "icu_unicode_version",
    "loread", "lowrite",
    "inet_server_addr", "inet_server_port", "inet_client_addr", "inet_client_port",
    "has_table_privilege", "has_schema_privilege", "has_database_privilege",
    "has_function_privilege", "has_column_privilege", "has_any_column_privilege",
    "has_sequence_privilege", "has_tablespace_privilege", "has_type_privilege",
    "has_foreign_data_wrapper_privilege", "has_server_privilege",
    "has_language_privilege", "has_parameter_privilege", "row_security_active",
    "obj_description", "shobj_description", "col_description", "format_type",
    "setval", "nextval", "currval", "lastval",
    "xpath", "xpath_exists", "json_table",
    "textin", "textout", "textrecv", "textsend",
    "varcharin", "varcharout", "bpcharin", "bpcharout",
    "namein", "nameout", "cstring_in", "cstring_out",
    "unknownin", "unknownout", "any_in", "any_out", "record_in", "record_out",
    "regclass", "regproc", "regprocedure", "regoper", "regoperator",
    "regtype", "regrole", "regnamespace", "regconfig", "regdictionary",
    "regcollation", "regdatabase", "oid", "xid", "xid8", "cid", "tid", "aclitem",
})

# Strict explicit allowlist of pure analytical, math, string, date, JSON, array,
# aggregate, and window functions permitted in read-only SELECT expressions.
# Every function outside this allowlist (including SPI executors like ts_stat/ts_rewrite
# and any future/extension catalog functions) is rejected fail-closed.
ALLOWED_FUNCTIONS: frozenset[str] = frozenset({
    # Conditional / null / grouping helpers
    "coalesce", "nullif", "greatest", "least", "num_nonnulls", "num_nulls", "grouping",
    # Aggregates & statistical functions
    "count", "sum", "avg", "min", "max", "any_value",
    "bool_and", "bool_or", "every", "bit_and", "bit_or", "bit_xor",
    "array_agg", "string_agg", "json_agg", "jsonb_agg",
    "json_object_agg", "jsonb_object_agg",
    "json_object_agg_strict", "jsonb_object_agg_strict",
    "json_object_agg_unique", "jsonb_object_agg_unique",
    "percentile_cont", "percentile_disc", "mode",
    "stddev", "stddev_pop", "stddev_samp", "variance", "var_pop", "var_samp",
    "corr", "covar_pop", "covar_samp",
    "regr_avgx", "regr_avgy", "regr_count", "regr_intercept",
    "regr_r2", "regr_slope", "regr_sxx", "regr_sxy", "regr_syy",
    "range_agg", "range_intersect_agg",
    # Window functions
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile",
    "lag", "lead", "first_value", "last_value", "nth_value",
    # Math & numeric
    "abs", "ceil", "ceiling", "floor", "round", "trunc", "mod", "div", "sign",
    "sqrt", "cbrt", "power", "pow", "exp", "ln", "log", "log10", "pi",
    "degrees", "radians", "sin", "cos", "tan", "asin", "acos", "atan", "atan2",
    "sinh", "cosh", "tanh", "width_bucket", "scale", "min_scale", "trim_scale",
    "gcd", "lcm", "factorial", "isfinite",
    # String & text
    "lower", "upper", "initcap", "btrim", "ltrim", "rtrim", "trim",
    "length", "char_length", "character_length", "octet_length", "bit_length",
    "left", "right", "substr", "substring", "strpos", "position", "overlay",
    "replace", "translate", "split_part", "concat", "concat_ws", "lpad", "rpad",
    "reverse", "repeat", "starts_with", "ascii", "chr", "to_hex",
    "md5", "sha224", "sha256", "sha384", "sha512", "encode", "decode",
    "format", "quote_ident", "quote_literal", "quote_nullable",
    "regexp_replace", "regexp_match", "regexp_matches", "regexp_split_to_array",
    "regexp_split_to_table", "regexp_count", "regexp_instr", "regexp_like",
    "regexp_substr", "string_to_array", "string_to_table",
    "normalize", "is_normalized", "parse_ident",
    # Date, time & interval
    "now", "date_trunc", "date_part", "date_bin", "extract", "age",
    "make_date", "make_time", "make_timestamp", "make_timestamptz", "make_interval",
    "to_timestamp", "to_date", "to_char", "to_number",
    "justify_days", "justify_hours", "justify_interval", "timezone",
    "clock_timestamp", "statement_timestamp", "transaction_timestamp",
    # Range helpers (for bitemporal tstzrange queries on v_deal_timeline)
    "tstzrange", "isempty", "lower_inc", "upper_inc", "lower_inf", "upper_inf",
    # JSON / JSONB
    "to_json", "to_jsonb", "array_to_json", "row_to_json",
    "json_build_array", "jsonb_build_array", "json_build_object", "jsonb_build_object",
    "json_object", "jsonb_object", "json_array_length", "jsonb_array_length",
    "json_typeof", "jsonb_typeof", "json_extract_path", "jsonb_extract_path",
    "json_extract_path_text", "jsonb_extract_path_text",
    "json_strip_nulls", "jsonb_strip_nulls", "jsonb_set", "jsonb_set_lax",
    "jsonb_insert", "jsonb_pretty",
    "jsonb_path_exists", "jsonb_path_match", "jsonb_path_query",
    "jsonb_path_query_array", "jsonb_path_query_first",
    "jsonb_path_exists_tz", "jsonb_path_match_tz", "jsonb_path_query_tz",
    "jsonb_path_query_array_tz", "jsonb_path_query_first_tz",
    "json_each", "jsonb_each", "json_each_text", "jsonb_each_text",
    "json_array_elements", "jsonb_array_elements",
    "json_array_elements_text", "jsonb_array_elements_text",
    "json_object_keys", "jsonb_object_keys",
    # Arrays & set generators
    "array_length", "array_dims", "array_lower", "array_upper", "array_ndims",
    "cardinality", "array_position", "array_positions", "array_append",
    "array_prepend", "array_cat", "array_remove", "array_replace",
    "array_to_string", "array_fill", "trim_array",
    "unnest", "generate_series", "generate_subscripts",
    # Pure non-SPI full-text search ranking/parsing helpers (explicitly excludes ts_stat/ts_rewrite/ts_debug)
    "to_tsvector", "to_tsquery", "plainto_tsquery", "phraseto_tsquery",
    "websearch_to_tsquery", "ts_rank", "ts_rank_cd", "ts_headline",
    "setweight", "strip", "numnode", "querytree",
})

# Pure set-returning functions permitted in FROM / LATERAL clauses (unqualified only).
ALLOWED_FROM_FUNCTIONS: frozenset[str] = frozenset({
    "generate_series", "unnest",
    "jsonb_each", "jsonb_each_text", "jsonb_array_elements",
    "jsonb_array_elements_text", "jsonb_object_keys",
    "json_each", "json_each_text", "json_array_elements",
    "json_array_elements_text", "json_object_keys",
    "string_to_table", "regexp_split_to_table",
})

# Postgres internal/OID/catalog-lookup pseudo-types.
FORBIDDEN_TYPE_NAMES: frozenset[str] = frozenset({
    "regclass", "regproc", "regprocedure", "regoper", "regoperator",
    "regtype", "regrole", "regnamespace", "regconfig", "regdictionary",
    "regcollation", "regdatabase",
    "oid", "xid", "xid8", "cid", "tid", "aclitem",
    "cstring", "internal", "opaque", "trigger", "event_trigger",
    "fdw_handler", "index_am_handler", "table_am_handler", "tsm_handler",
    "language_handler", "any", "anyelement", "anyarray", "anynonarray",
    "anyenum", "anyrange", "anymultirange", "anycompatible", "void",
})

TYPED_LITERAL_TYPES: frozenset[str] = frozenset({
    "date", "time", "timestamp", "timestamptz", "tstzrange", "interval",
    "numeric", "decimal", "int", "int2", "int4", "int8",
    "integer", "bigint", "smallint", "real", "float4", "float8",
    "boolean", "bool", "text", "varchar", "char", "uuid", "json", "jsonb",
})

INTERVAL_UNITS: frozenset[str] = frozenset({
    "year", "month", "day", "hour", "minute", "second",
    "years", "months", "days", "hours", "minutes", "seconds",
})

CLAUSE_STOP_KEYWORDS: frozenset[str] = frozenset({
    "from", "where", "group", "having", "window",
    "union", "intersect", "except",
    "order", "limit", "offset", "fetch", "for", "into",
    "join", "inner", "left", "right", "full", "cross", "natural", "outer",
    "on", "using", "when", "then", "else", "end",
})

RESERVED_ALIAS_KEYWORDS: frozenset[str] = CLAUSE_STOP_KEYWORDS | frozenset({
    "select", "with", "as", "and", "or", "not", "in", "is", "between",
    "like", "ilike", "similar", "distinct", "all", "case", "cast",
    "exists", "null", "true", "false", "lateral", "only", "rows", "range", "groups",
})

RESERVED_PRIMARY_KEYWORDS: frozenset[str] = frozenset({
    "from", "where", "group", "having", "window",
    "union", "intersect", "except",
    "order", "limit", "offset", "fetch", "for", "into",
    "join", "inner", "outer", "full", "cross", "natural",
    "on", "using", "when", "then", "else", "end",
    "select", "with", "as", "and", "or", "not", "in", "is",
    "between", "like", "ilike", "similar", "distinct",
})

TWO_CHAR_OPS = frozenset({
    "::", "=>", ":=", "||", "<>", "!=", "<=", ">=", "->", "#>", "@>", "<@", "&&", "!~", "~*", "<<", ">>",
})
THREE_CHAR_OPS = frozenset({"->>", "#>>", "!~*"})
SINGLE_CHAR_TOKENS = {
    "(": "LPAREN", ")": "RPAREN",
    "[": "LBRACKET", "]": "RBRACKET",
    ",": "COMMA", ".": "DOT", ";": "SEMICOLON",
    "+": "OP", "-": "OP", "*": "STAR", "/": "OP", "^": "OP",
    "=": "OP", "<": "OP", ">": "OP", "~": "OP", "&": "OP", "|": "OP", "#": "OP",
}
COMPARISON_OPS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">=", "~", "~*", "!~", "!~*", "@>", "<@", "&&"})
ADDITIVE_OPS = frozenset({"+", "-", "||", "->", "->>", "#>", "#>>", "&", "|", "#", "<<", ">>"})


class SQLValidationError(QueryError):
    """Raised when SQL text or parameter bindings violate the read-only AST policy."""


class SQLQueryLimitError(QueryError):
    """Raised when a query batch exceeds query-count, row-count, or JSON byte caps."""


class SQLExecutionError(QueryError):
    """Safe runtime error; never exposes DSNs, credentials, or raw database internals."""

    def __init__(self, message: str, *, diagnostic: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        if diagnostic is not None:
            self.diagnostic: dict[str, Any] = dict(diagnostic)
        else:
            self.diagnostic = {
                "code": "execution_error",
                "query_name": None,
                "message": message,
                "hint": "",
                "retryable": False,
            }


_PG_OID_TYPES: dict[int, str] = {
    16: "boolean",
    19: "text",
    20: "bigint",
    21: "integer",
    23: "integer",
    25: "text",
    114: "json",
    700: "numeric",
    701: "numeric",
    1000: "boolean[]",
    1007: "integer[]",
    1009: "text[]",
    1015: "text[]",
    1016: "integer[]",
    1042: "text",
    1043: "text",
    1082: "date",
    1114: "timestamp",
    1184: "timestamptz",
    1231: "numeric[]",
    1700: "numeric",
    2950: "uuid",
    3802: "jsonb",
    3910: "tstzrange",
}


def _pg_type_name(type_code: int | None) -> str:
    if type_code is None:
        return "unknown"
    return _PG_OID_TYPES.get(type_code, "unknown")


@dataclass(frozen=True)
class Token:
    kind: str
    raw: str
    value: str
    pos: int


@dataclass(frozen=True)
class ValidatedQuery:
    sql: str
    exec_sql: str
    parameters: tuple[str, ...]
    views: tuple[str, ...]
    ctes: tuple[str, ...]


@dataclass(frozen=True)
class QuerySpec:
    name: str
    sql: str
    params: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class QueryResult:
    name: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    column_types: list[str] = field(default_factory=list)
    truncated: bool = False
    lineage_col: str | None = None
    execution_ms: float = 0.0
    error: dict[str, Any] | None = None

    def to_dataset_envelope(self) -> dict[str, Any]:
        """Return canonical Wave 4 dataset envelope {columns, rows, row_count, truncated, lineage_col, execution_ms, error}."""
        cols = [
            {
                "name": col,
                "type": self.column_types[idx] if idx < len(self.column_types) else "unknown",
            }
            for idx, col in enumerate(self.columns)
        ]
        return {
            "columns": cols,
            "rows": list(self.rows),
            "row_count": self.row_count,
            "truncated": self.truncated,
            "lineage_col": self.lineage_col,
            "execution_ms": round(float(self.execution_ms), 2),
            "error": deepcopy(self.error) if self.error is not None else None,
        }


def _is_ascii_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _is_ascii_ident_start(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ch == "_"


def _is_forbidden_function_name(name: str) -> bool:
    lowered = name.lower()
    stripped = lowered.lstrip("_")
    if lowered in FORBIDDEN_FUNCTIONS or stripped in FORBIDDEN_FUNCTIONS:
        return True
    return any(
        lowered.startswith(prefix) or stripped.startswith(prefix)
        for prefix in FORBIDDEN_FUNCTION_PREFIXES
    )


def _check_function_name(name: str) -> None:
    lowered = name.lower()
    if _is_forbidden_function_name(lowered):
        raise SQLValidationError(f"Function '{name}' is not allowed in read-only queries")
    if lowered not in ALLOWED_FUNCTIONS:
        raise SQLValidationError(f"Function '{name}' is not in the read-only SQL allowlist")


def tokenize(sql_text: str) -> list[Token]:
    """Lex PostgreSQL SELECT SQL strictly, rejecting comments-tricks, $$, U&, E'', and stray %."""
    if not isinstance(sql_text, str) or not sql_text.strip():
        raise SQLValidationError("SQL query must be a non-empty string")
    if len(sql_text) > MAX_SQL_LENGTH:
        raise SQLValidationError(f"SQL query exceeds the {MAX_SQL_LENGTH}-character limit")
    if "\x00" in sql_text:
        raise SQLValidationError("SQL query must not contain NUL bytes")
    for ch in sql_text:
        if ord(ch) < 32 and ch not in "\t\n\r":
            raise SQLValidationError("SQL query contains disallowed control characters")

    tokens: list[Token] = []
    i = 0
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        if ch in ASCII_WHITESPACE:
            i += 1
            continue

        # Single-line comment: -- ... (Postgres terminates on either CR or LF).
        if ch == "-" and i + 1 < n and sql_text[i + 1] == "-":
            i += 2
            while i < n and sql_text[i] not in "\r\n":
                i += 1
            continue

        # Nested block comment: /* ... /* ... */ ... */
        if ch == "/" and i + 1 < n and sql_text[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if sql_text[i] == "/" and i + 1 < n and sql_text[i + 1] == "*":
                    depth += 1
                    i += 2
                elif sql_text[i] == "*" and i + 1 < n and sql_text[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth != 0:
                raise SQLValidationError("Unterminated block comment in SQL query")
            continue

        # Reject dollar-quoting ($$, $tag$) and positional parameters ($1).
        if ch == "$":
            raise SQLValidationError("Dollar-quoted strings and positional parameters ($...) are not allowed")

        # Reject SQLite/JDBC '?' placeholders.
        if ch == "?":
            raise SQLValidationError("Positional '?' placeholder is not allowed; use %(param_name)s")

        # Named psycopg parameter %(param_name)s only; reject unnamed %s and stray %.
        if ch == "%":
            match = NAMED_PARAM_RE.match(sql_text, i)
            if not match:
                raise SQLValidationError(
                    "Invalid parameter placeholder or '%' syntax; use %(param_name)s for parameters"
                )
            tokens.append(Token("PARAM", match.group(0), match.group(1), i))
            i = match.end()
            continue

        # Standard SQL single-quoted string literal ('...' with '' escape).
        if ch == "'":
            start = i
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                if sql_text[i] == "'":
                    if i + 1 < n and sql_text[i + 1] == "'":
                        chars.append("'")
                        i += 2
                    else:
                        i += 1
                        closed = True
                        break
                else:
                    chars.append(sql_text[i])
                    i += 1
            if not closed:
                raise SQLValidationError("Unterminated string literal in SQL query")
            tokens.append(Token("STRING", sql_text[start:i], "".join(chars), start))
            continue

        # Double-quoted identifier ("..." with "" escape).
        if ch == '"':
            start = i
            i += 1
            chars = []
            closed = False
            while i < n:
                if sql_text[i] == '"':
                    if i + 1 < n and sql_text[i + 1] == '"':
                        chars.append('"')
                        i += 2
                    else:
                        i += 1
                        closed = True
                        break
                else:
                    chars.append(sql_text[i])
                    i += 1
            if not closed:
                raise SQLValidationError("Unterminated quoted identifier in SQL query")
            value = "".join(chars)
            if not value:
                raise SQLValidationError("Empty quoted identifier is not allowed")
            tokens.append(Token("QIDENT", sql_text[start:i], value, start))
            continue

        # Reject non-standard prefixed literals / unicode-escaped identifiers (U&'...', U&"...", E'...', B'...', X'...', N'...').
        if ch in "uU" and i + 2 < n and sql_text[i + 1] == "&" and sql_text[i + 2] in "'\"":
            raise SQLValidationError("Unicode-escaped literals and identifiers (U&...) are not allowed")
        if ch in "eEbBxXnN" and i + 1 < n and sql_text[i + 1] == "'":
            raise SQLValidationError("Prefixed string literals (E'...', B'...', X'...', N'...') are not allowed")

        # Numeric literal (ASCII digits only; guard against '.' followed by identifier).
        if _is_ascii_digit(ch) or (ch == "." and i + 1 < n and _is_ascii_digit(sql_text[i + 1])):
            match = NUMBER_RE.match(sql_text, i)
            if match is None:
                raise SQLValidationError("Invalid numeric literal in SQL query")
            end = match.end()
            if end < n and (_is_ascii_ident_start(sql_text[end]) or not sql_text[end].isascii()):
                raise SQLValidationError("Invalid numeric literal in SQL query")
            raw = match.group(0)
            tokens.append(Token("NUMBER", raw, raw, i))
            i = end
            continue

        # Unquoted identifier or keyword (ASCII only).
        if _is_ascii_ident_start(ch):
            match = IDENT_RE.match(sql_text, i)
            if match is None:
                raise SQLValidationError("Invalid identifier in SQL query")
            raw = match.group(0)
            tokens.append(Token("IDENT", raw, raw.lower(), i))
            i = match.end()
            continue

        # Multi-char operators.
        if i + 3 <= n and sql_text[i:i + 3] in THREE_CHAR_OPS:
            op = sql_text[i:i + 3]
            tokens.append(Token("OP", op, op, i))
            i += 3
            continue
        if i + 2 <= n and sql_text[i:i + 2] in TWO_CHAR_OPS:
            op = sql_text[i:i + 2]
            kind = "TYPECAST" if op == "::" else ("NAMED_ARG" if op in {"=>", ":="} else "OP")
            tokens.append(Token(kind, op, op, i))
            i += 2
            continue

        # Single-char operators & punctuation.
        if ch in SINGLE_CHAR_TOKENS:
            tokens.append(Token(SINGLE_CHAR_TOKENS[ch], ch, ch, i))
            i += 1
            continue

        raise SQLValidationError(f"Unsupported character '{ch}' in SQL query")

    return tokens


def _reconstruct_exec_sql(tokens: Sequence[Token], *, has_params: bool) -> str:
    """Build comment-free, semicolon-free SQL from verified tokens, escaping % in literals if parameterized."""
    parts: list[str] = []
    for token in tokens:
        raw = token.raw
        if has_params and token.kind in {"STRING", "QIDENT"}:
            raw = raw.replace("%", "%%")
        parts.append(raw)
    return " ".join(parts)


class _Parser:
    """Recursive-descent PostgreSQL SELECT/WITH AST validator."""

    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.pos = 0
        self.depth = 0
        self.params: list[str] = []
        self.views: list[str] = []
        self.ctes: list[str] = []

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_AST_DEPTH:
            raise SQLValidationError("SQL query nesting exceeds maximum allowed depth")

    def _exit(self) -> None:
        self.depth -= 1

    def _peek(self, offset: int = 0) -> Token | None:
        idx = self.pos + offset
        return self.tokens[idx] if 0 <= idx < len(self.tokens) else None

    def _advance(self) -> Token:
        tok = self._peek()
        if tok is None:
            raise SQLValidationError("Unexpected end of SQL query")
        self.pos += 1
        return tok

    def _is_kw(self, word: str, offset: int = 0) -> bool:
        tok = self._peek(offset)
        return tok is not None and tok.kind == "IDENT" and tok.value == word

    def _is_any_kw(self, words: frozenset[str], offset: int = 0) -> bool:
        tok = self._peek(offset)
        return tok is not None and tok.kind == "IDENT" and tok.value in words

    def _consume_kw(self, word: str) -> bool:
        if self._is_kw(word):
            self.pos += 1
            return True
        return False

    def _expect_kw(self, word: str) -> Token:
        tok = self._peek()
        if tok is None or tok.kind != "IDENT" or tok.value != word:
            raise SQLValidationError(f"Expected keyword '{word.upper()}' in SQL query")
        self.pos += 1
        return tok

    def _is_kind(self, kind: str, offset: int = 0) -> bool:
        tok = self._peek(offset)
        return tok is not None and tok.kind == kind

    def _consume_kind(self, kind: str) -> Token | None:
        if self._is_kind(kind):
            return self._advance()
        return None

    def _expect_kind(self, kind: str, label: str) -> Token:
        tok = self._peek()
        if tok is None or tok.kind != kind:
            raise SQLValidationError(f"Expected {label} in SQL query")
        self.pos += 1
        return tok

    def _expect_ident(self, *, allow_reserved: bool = False) -> Token:
        tok = self._peek()
        if tok is None or tok.kind not in {"IDENT", "QIDENT"}:
            raise SQLValidationError("Expected identifier in SQL query")
        if not allow_reserved and tok.kind == "IDENT" and tok.value in RESERVED_ALIAS_KEYWORDS:
            raise SQLValidationError(f"Unexpected keyword '{tok.raw}' where identifier was expected")
        self.pos += 1
        return tok

    def _starts_subquery_inside_parens(self) -> bool:
        """Look ahead past any nested '(' to see if a parenthesized construct is a SELECT/WITH query."""
        offset = 0
        while self._is_kind("LPAREN", offset):
            offset += 1
        return self._is_kw("select", offset) or self._is_kw("with", offset)

    def parse(self) -> None:
        if not (self._is_kw("select") or self._is_kw("with") or (
            self._is_kind("LPAREN") and self._starts_subquery_inside_parens()
        )):
            raise SQLValidationError("Only single SELECT or WITH ... SELECT queries are allowed")
        self._parse_query(frozenset())
        if self._peek() is not None:
            tok = self._peek()
            assert tok is not None
            raise SQLValidationError(f"Unexpected trailing token '{tok.raw}' in SQL query")

    def _parse_query(self, outer_ctes: frozenset[str]) -> None:
        self._enter()
        try:
            visible_ctes = set(outer_ctes)
            if self._consume_kw("with"):
                recursive = self._consume_kw("recursive")
                while True:
                    name_tok = self._expect_ident()
                    cte_name = name_tok.value
                    # Optional column name list: cte(a, b)
                    if self._consume_kind("LPAREN"):
                        self._expect_ident(allow_reserved=True)
                        while self._consume_kind("COMMA"):
                            self._expect_ident(allow_reserved=True)
                        self._expect_kind("RPAREN", "')'")
                    self._expect_kw("as")
                    if self._consume_kw("not"):
                        self._expect_kw("materialized")
                    else:
                        self._consume_kw("materialized")
                    self._expect_kind("LPAREN", "'('")
                    body_ctes = frozenset(visible_ctes | {cte_name}) if recursive else frozenset(visible_ctes)
                    self._parse_query(body_ctes)
                    self._expect_kind("RPAREN", "')'")
                    visible_ctes.add(cte_name)
                    if cte_name not in self.ctes:
                        self.ctes.append(cte_name)
                    if not self._consume_kind("COMMA"):
                        break

            ctes = frozenset(visible_ctes)
            self._parse_query_term(ctes)
            while self._is_any_kw(frozenset({"union", "intersect", "except"})):
                self._advance()
                if not self._consume_kw("all"):
                    self._consume_kw("distinct")
                self._parse_query_term(ctes)

            self._parse_query_tail(ctes)
        finally:
            self._exit()

    def _parse_query_term(self, ctes: frozenset[str]) -> None:
        self._enter()
        try:
            if self._consume_kind("LPAREN"):
                self._parse_query(ctes)
                self._expect_kind("RPAREN", "')'")
                return
            self._parse_select_core(ctes)
        finally:
            self._exit()

    def _parse_select_core(self, ctes: frozenset[str]) -> None:
        self._expect_kw("select")
        if self._consume_kw("all"):
            pass
        elif self._consume_kw("distinct"):
            if self._consume_kw("on"):
                self._expect_kind("LPAREN", "'('")
                self._parse_expr_list(ctes)
                self._expect_kind("RPAREN", "')'")

        # Select target list (non-empty).
        self._parse_select_item(ctes)
        while self._consume_kind("COMMA"):
            self._parse_select_item(ctes)

        if self._is_kw("into"):
            raise SQLValidationError("SELECT INTO is not allowed")

        if self._consume_kw("from"):
            self._parse_table_ref(ctes)
            while self._consume_kind("COMMA"):
                self._parse_table_ref(ctes)

        if self._consume_kw("where"):
            self._parse_expr(ctes)

        if self._consume_kw("group"):
            self._expect_kw("by")
            if not self._consume_kw("all"):
                self._consume_kw("distinct")
            self._parse_group_by_item(ctes)
            while self._consume_kind("COMMA"):
                self._parse_group_by_item(ctes)

        if self._consume_kw("having"):
            self._parse_expr(ctes)

        if self._consume_kw("window"):
            while True:
                self._expect_ident()
                self._expect_kw("as")
                self._expect_kind("LPAREN", "'('")
                self._parse_window_spec(ctes)
                self._expect_kind("RPAREN", "')'")
                if not self._consume_kind("COMMA"):
                    break

        self._parse_query_tail(ctes)

    def _parse_query_tail(self, ctes: frozenset[str]) -> None:
        if self._consume_kw("order"):
            self._expect_kw("by")
            self._parse_order_list(ctes)

        # LIMIT / OFFSET / FETCH can appear in either order.
        while True:
            if self._consume_kw("limit"):
                if not self._consume_kw("all"):
                    self._parse_expr(ctes)
            elif self._consume_kw("offset"):
                self._parse_expr(ctes)
                if not self._consume_kw("row"):
                    self._consume_kw("rows")
            elif self._consume_kw("fetch"):
                if not (self._consume_kw("first") or self._consume_kw("next")):
                    raise SQLValidationError("Expected FIRST or NEXT after FETCH")
                if not (self._is_kw("row") or self._is_kw("rows")):
                    self._parse_expr(ctes)
                if not (self._consume_kw("row") or self._consume_kw("rows")):
                    raise SQLValidationError("Expected ROW or ROWS in FETCH clause")
                if self._consume_kw("only"):
                    pass
                elif self._consume_kw("with"):
                    self._expect_kw("ties")
                else:
                    raise SQLValidationError("Expected ONLY or WITH TIES in FETCH clause")
            else:
                break

        if self._is_kw("for"):
            raise SQLValidationError("Row-level locking clauses (FOR UPDATE / FOR SHARE) are not allowed")

    def _parse_select_item(self, ctes: frozenset[str]) -> None:
        if self._consume_kind("STAR"):
            return
        self._parse_expr(ctes)
        if self._consume_kw("as"):
            self._expect_ident(allow_reserved=True)
        else:
            tok = self._peek()
            if tok is not None and (
                tok.kind == "QIDENT"
                or (tok.kind == "IDENT" and tok.value not in CLAUSE_STOP_KEYWORDS)
            ):
                self._advance()

    def _parse_group_by_item(self, ctes: frozenset[str]) -> None:
        if self._is_kw("rollup") or self._is_kw("cube"):
            self._advance()
            self._expect_kind("LPAREN", "'('")
            if not self._is_kind("RPAREN"):
                self._parse_grouping_element_list(ctes)
            self._expect_kind("RPAREN", "')'")
            return
        if self._is_kw("grouping") and self._is_kw("sets", 1):
            self._advance()
            self._advance()
            self._expect_kind("LPAREN", "'('")
            self._parse_grouping_element_list(ctes)
            self._expect_kind("RPAREN", "')'")
            return
        if self._is_kind("LPAREN") and self._is_kind("RPAREN", 1):
            self._advance()
            self._advance()
            return
        self._parse_expr(ctes)

    def _parse_grouping_element_list(self, ctes: frozenset[str]) -> None:
        self._parse_group_by_item(ctes)
        while self._consume_kind("COMMA"):
            self._parse_group_by_item(ctes)

    def _parse_table_ref(self, ctes: frozenset[str]) -> None:
        self._enter()
        try:
            self._parse_table_primary(ctes)
            while self._is_join_start():
                natural = self._consume_kw("natural")
                cross = False
                if not natural and self._consume_kw("cross"):
                    cross = True
                elif self._consume_kw("inner"):
                    pass
                elif self._consume_kw("left") or self._consume_kw("right") or self._consume_kw("full"):
                    self._consume_kw("outer")
                self._expect_kw("join")
                self._parse_table_primary(ctes)
                if not natural and not cross:
                    if self._consume_kw("on"):
                        self._parse_expr(ctes)
                    elif self._consume_kw("using"):
                        self._expect_kind("LPAREN", "'('")
                        self._expect_ident(allow_reserved=True)
                        while self._consume_kind("COMMA"):
                            self._expect_ident(allow_reserved=True)
                        self._expect_kind("RPAREN", "')'")
        finally:
            self._exit()

    def _is_join_start(self) -> bool:
        return self._is_any_kw(frozenset({"join", "inner", "left", "right", "full", "cross", "natural"}))

    def _parse_table_primary(self, ctes: frozenset[str]) -> None:
        self._enter()
        try:
            is_lateral = self._consume_kw("lateral")

            if self._is_kind("LPAREN"):
                self._advance()
                if self._starts_subquery_inside_parens():
                    self._parse_query(ctes)
                else:
                    if is_lateral:
                        raise SQLValidationError("LATERAL must precede a subquery or allowlisted set-returning function")
                    self._parse_table_ref(ctes)
                self._expect_kind("RPAREN", "')'")
                self._parse_optional_table_alias()
                return

            if self._is_kw("rows") and self._is_kw("from", 1):
                raise SQLValidationError("ROWS FROM(...) is not allowed in FROM clause")

            is_only = self._consume_kw("only")
            if is_only and is_lateral:
                raise SQLValidationError("Invalid LATERAL ONLY syntax")

            first = self._expect_ident()

            # Set-returning function call in FROM clause (unqualified, strictly allowlisted).
            if self._is_kind("LPAREN"):
                if is_only:
                    raise SQLValidationError("ONLY cannot precede a function call")
                func_name = first.value.lower()
                if func_name not in ALLOWED_FROM_FUNCTIONS:
                    raise SQLValidationError(f"Function '{first.raw}' is not allowed in FROM clause")
                self._advance()  # '('
                if not self._is_kind("RPAREN"):
                    self._parse_func_arg_list(ctes)
                self._expect_kind("RPAREN", "')'")
                if self._is_kw("with") and self._is_kw("ordinality", 1):
                    self._advance()
                    self._advance()
                self._parse_optional_table_alias(allow_col_types=True)
                return

            # Schema-qualified relation or schema-qualified function (strictly checked).
            if self._consume_kind("DOT"):
                second = self._expect_ident(allow_reserved=True)
                if self._is_kind("DOT"):
                    raise SQLValidationError("Three-part catalog.schema.table references are not allowed")
                if self._is_kind("LPAREN"):
                    raise SQLValidationError("Schema-qualified functions are not allowed")
                if is_lateral:
                    raise SQLValidationError("LATERAL requires a subquery or allowlisted set-returning function")
                schema_name = first.value
                view_name = second.value
                if schema_name != ALLOWED_SCHEMA or view_name not in CANONICAL_VIEWS:
                    raise SQLValidationError(
                        f"Relation '{schema_name}.{view_name}' is not an allowlisted {ALLOWED_SCHEMA} view"
                    )
                if view_name not in self.views:
                    self.views.append(view_name)
                self._parse_optional_table_alias()
                return

            if is_lateral:
                raise SQLValidationError("LATERAL requires a subquery or allowlisted set-returning function")

            rel_name = first.value
            if rel_name in ctes:
                pass
            elif rel_name in CANONICAL_VIEWS:
                if rel_name not in self.views:
                    self.views.append(rel_name)
            else:
                raise SQLValidationError(
                    f"Relation '{rel_name}' is not an allowlisted {ALLOWED_SCHEMA} view or CTE"
                )
            self._parse_optional_table_alias()
        finally:
            self._exit()

    def _parse_optional_table_alias(self, *, allow_col_types: bool = False) -> None:
        has_as = self._consume_kw("as")
        tok = self._peek()
        if has_as:
            self._expect_ident(allow_reserved=True)
        elif tok is not None and (
            tok.kind == "QIDENT"
            or (tok.kind == "IDENT" and tok.value not in RESERVED_ALIAS_KEYWORDS)
        ):
            self._advance()
        else:
            return

        # Optional column alias list: alias(c1, c2) or alias(c1 text, c2 int)
        if self._consume_kind("LPAREN"):
            while True:
                self._expect_ident(allow_reserved=True)
                if allow_col_types and not (self._is_kind("COMMA") or self._is_kind("RPAREN")):
                    self._parse_type_name()
                if not self._consume_kind("COMMA"):
                    break
            self._expect_kind("RPAREN", "')'")

    def _parse_expr_list(self, ctes: frozenset[str]) -> None:
        self._parse_expr(ctes)
        while self._consume_kind("COMMA"):
            self._parse_expr(ctes)

    def _parse_func_arg(self, ctes: frozenset[str]) -> None:
        # Support PostgreSQL named function arguments: func(arg_name => expr) or func(arg_name := expr).
        tok = self._peek()
        if (
            tok is not None
            and tok.kind in {"IDENT", "QIDENT"}
            and self._is_kind("NAMED_ARG", 1)
            and not (tok.kind == "IDENT" and tok.value in FORBIDDEN_NILADIC_KEYWORDS)
        ):
            self._advance()  # arg_name
            self._advance()  # '=>' or ':='
        self._parse_expr(ctes)

    def _parse_func_arg_list(self, ctes: frozenset[str]) -> None:
        self._parse_func_arg(ctes)
        while self._consume_kind("COMMA"):
            self._parse_func_arg(ctes)

    def _parse_expr(self, ctes: frozenset[str]) -> None:
        self._enter()
        try:
            self._parse_or(ctes)
        finally:
            self._exit()

    def _parse_or(self, ctes: frozenset[str]) -> None:
        self._parse_and(ctes)
        while self._consume_kw("or"):
            self._parse_and(ctes)

    def _parse_and(self, ctes: frozenset[str]) -> None:
        self._parse_not(ctes)
        while self._consume_kw("and"):
            self._parse_not(ctes)

    def _parse_not(self, ctes: frozenset[str]) -> None:
        if self._consume_kw("not"):
            self._parse_not(ctes)
            return
        self._parse_comparison(ctes)

    def _parse_comparison(self, ctes: frozenset[str]) -> None:
        self._parse_additive(ctes)
        while True:
            if self._consume_kw("isnull") or self._consume_kw("notnull"):
                continue
            if self._consume_kw("is"):
                self._consume_kw("not")
                if self._consume_kw("distinct"):
                    self._expect_kw("from")
                    self._parse_additive(ctes)
                elif (
                    self._consume_kw("null")
                    or self._consume_kw("true")
                    or self._consume_kw("false")
                    or self._consume_kw("unknown")
                ):
                    pass
                else:
                    raise SQLValidationError("Invalid IS predicate in SQL query")
                continue

            negated = False
            if self._is_kw("not") and (
                self._is_kw("in", 1)
                or self._is_kw("between", 1)
                or self._is_kw("like", 1)
                or self._is_kw("ilike", 1)
                or self._is_kw("similar", 1)
            ):
                self._advance()
                negated = True

            if self._consume_kw("in"):
                self._expect_kind("LPAREN", "'('")
                if self._starts_subquery_inside_parens():
                    self._parse_query(ctes)
                else:
                    self._parse_expr_list(ctes)
                self._expect_kind("RPAREN", "')'")
                continue

            if self._consume_kw("between"):
                if not self._consume_kw("symmetric"):
                    self._consume_kw("asymmetric")
                self._parse_additive(ctes)
                self._expect_kw("and")
                self._parse_additive(ctes)
                continue

            if self._consume_kw("like") or self._consume_kw("ilike"):
                self._parse_additive(ctes)
                if self._consume_kw("escape"):
                    self._parse_additive(ctes)
                continue

            if self._consume_kw("similar"):
                self._expect_kw("to")
                self._parse_additive(ctes)
                if self._consume_kw("escape"):
                    self._parse_additive(ctes)
                continue

            if negated:
                raise SQLValidationError("Invalid NOT predicate in SQL query")

            tok = self._peek()
            if tok is not None and tok.kind == "OP" and tok.value in COMPARISON_OPS:
                self._advance()
                if self._is_any_kw(frozenset({"any", "some", "all"})) and self._is_kind("LPAREN", 1):
                    self._advance()
                    self._advance()  # '('
                    if self._starts_subquery_inside_parens():
                        self._parse_query(ctes)
                    else:
                        self._parse_expr(ctes)
                    self._expect_kind("RPAREN", "')'")
                else:
                    self._parse_additive(ctes)
                continue
            break

    def _parse_additive(self, ctes: frozenset[str]) -> None:
        self._parse_multiplicative(ctes)
        while True:
            tok = self._peek()
            if tok is not None and tok.kind == "OP" and tok.value in ADDITIVE_OPS:
                self._advance()
                self._parse_multiplicative(ctes)
            else:
                break

    def _parse_multiplicative(self, ctes: frozenset[str]) -> None:
        self._parse_power(ctes)
        while True:
            tok = self._peek()
            if tok is not None and (tok.kind == "STAR" or (tok.kind == "OP" and tok.value == "/")):
                self._advance()
                self._parse_power(ctes)
            else:
                break

    def _parse_power(self, ctes: frozenset[str]) -> None:
        self._parse_at_time_zone(ctes)
        while True:
            tok = self._peek()
            if tok is not None and tok.kind == "OP" and tok.value == "^":
                self._advance()
                self._parse_at_time_zone(ctes)
            else:
                break

    def _parse_at_time_zone(self, ctes: frozenset[str]) -> None:
        self._parse_unary(ctes)
        while True:
            if self._is_kw("at") and self._is_kw("time", 1) and self._is_kw("zone", 2):
                self._advance()
                self._advance()
                self._advance()
                self._parse_unary(ctes)
            elif self._consume_kw("collate"):
                # Reject schema-qualified collations.
                self._expect_ident(allow_reserved=True)
                if self._is_kind("DOT"):
                    raise SQLValidationError("Schema-qualified collations are not allowed")
            else:
                break

    def _parse_unary(self, ctes: frozenset[str]) -> None:
        tok = self._peek()
        if tok is not None and tok.kind == "OP" and tok.value in {"+", "-"}:
            self._advance()
            self._parse_unary(ctes)
            return
        self._parse_postfix(ctes)

    def _parse_postfix(self, ctes: frozenset[str]) -> None:
        self._parse_primary(ctes)
        while True:
            if self._consume_kind("TYPECAST"):
                self._parse_type_name()
            elif self._consume_kind("LBRACKET"):
                if not self._is_kind("RBRACKET"):
                    self._parse_expr(ctes)
                self._expect_kind("RBRACKET", "']'")
            else:
                break

    def _parse_primary(self, ctes: frozenset[str]) -> None:
        tok = self._peek()
        if tok is None:
            raise SQLValidationError("Unexpected end of expression in SQL query")

        if tok.kind == "PARAM":
            self._advance()
            if tok.value not in self.params:
                self.params.append(tok.value)
            return

        if tok.kind in {"NUMBER", "STRING"}:
            self._advance()
            return

        if tok.kind == "LPAREN":
            self._advance()
            if self._starts_subquery_inside_parens():
                self._parse_query(ctes)
            else:
                self._parse_expr_list(ctes)
            self._expect_kind("RPAREN", "')'")
            return

        if tok.kind == "IDENT":
            kw = tok.value

            if kw in FORBIDDEN_NILADIC_KEYWORDS:
                raise SQLValidationError(f"System identifier '{tok.raw}' is not allowed in read-only queries")

            if kw in SAFE_NILADIC_KEYWORDS:
                self._advance()
                # CURRENT_TIME(precision) / CURRENT_TIMESTAMP(precision)
                if kw in {"current_time", "current_timestamp", "localtime", "localtimestamp"} and self._consume_kind("LPAREN"):
                    self._expect_kind("NUMBER", "precision")
                    self._expect_kind("RPAREN", "')'")
                return

            if kw == "exists":
                self._advance()
                self._expect_kind("LPAREN", "'('")
                self._parse_query(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "case":
                self._advance()
                if not self._is_kw("when"):
                    self._parse_expr(ctes)
                if not self._is_kw("when"):
                    raise SQLValidationError("CASE expression requires at least one WHEN branch")
                while self._consume_kw("when"):
                    self._parse_expr(ctes)
                    self._expect_kw("then")
                    self._parse_expr(ctes)
                if self._consume_kw("else"):
                    self._parse_expr(ctes)
                self._expect_kw("end")
                return

            if kw == "cast" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                self._parse_expr(ctes)
                self._expect_kw("as")
                self._parse_type_name()
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "array":
                if self._is_kind("LBRACKET", 1):
                    self._advance()
                    self._advance()  # '['
                    if not self._is_kind("RBRACKET"):
                        self._parse_expr_list(ctes)
                    self._expect_kind("RBRACKET", "']'")
                    return
                if self._is_kind("LPAREN", 1):
                    self._advance()
                    self._advance()  # '('
                    self._parse_query(ctes)
                    self._expect_kind("RPAREN", "')'")
                    return

            if kw == "row" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                if not self._is_kind("RPAREN"):
                    self._parse_expr_list(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "extract" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                self._expect_ident(allow_reserved=True)
                self._expect_kw("from")
                self._parse_expr(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "trim" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                if self._consume_kw("leading") or self._consume_kw("trailing") or self._consume_kw("both"):
                    if not self._is_kw("from"):
                        self._parse_expr(ctes)
                    self._expect_kw("from")
                    self._parse_expr(ctes)
                else:
                    self._parse_expr(ctes)
                    if self._consume_kw("from"):
                        self._parse_expr(ctes)
                    elif self._consume_kind("COMMA"):
                        self._parse_expr(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "substring" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                self._parse_expr(ctes)
                if self._consume_kw("from"):
                    self._parse_expr(ctes)
                    if self._consume_kw("for"):
                        self._parse_expr(ctes)
                elif self._consume_kw("for"):
                    self._parse_expr(ctes)
                else:
                    while self._consume_kind("COMMA"):
                        self._parse_expr(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "overlay" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                self._parse_expr(ctes)
                self._expect_kw("placing")
                self._parse_expr(ctes)
                self._expect_kw("from")
                self._parse_expr(ctes)
                if self._consume_kw("for"):
                    self._parse_expr(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            if kw == "position" and self._is_kind("LPAREN", 1):
                self._advance()
                self._advance()  # '('
                self._parse_additive(ctes)
                self._expect_kw("in")
                self._parse_expr(ctes)
                self._expect_kind("RPAREN", "')'")
                return

            # Typed literals: DATE '...', TIMESTAMP WITH TIME ZONE '...', INTERVAL '7 days', etc.
            if kw in TYPED_LITERAL_TYPES:
                if self._is_kind("STRING", 1):
                    self._advance()
                    self._advance()
                    if kw == "interval":
                        self._consume_optional_interval_units()
                    return
                if kw in {"timestamp", "time"} and (
                    (self._is_kw("with", 1) or self._is_kw("without", 1))
                    and self._is_kw("time", 2)
                    and self._is_kw("zone", 3)
                    and self._is_kind("STRING", 4)
                ):
                    self.pos += 5
                    return

        if tok.kind == "IDENT":
            if tok.value in RESERVED_PRIMARY_KEYWORDS:
                raise SQLValidationError(f"Unexpected keyword '{tok.raw}' in SQL expression")
            if tok.value in {"left", "right"} and not self._is_kind("LPAREN", 1):
                raise SQLValidationError(f"Unexpected keyword '{tok.raw}' in SQL expression")

        if tok.kind in {"IDENT", "QIDENT"}:
            self._parse_ident_or_call(ctes)
            return

        raise SQLValidationError(f"Unexpected token '{tok.raw}' in SQL expression")

    def _consume_optional_interval_units(self) -> None:
        if self._is_any_kw(INTERVAL_UNITS):
            self._advance()
            if self._consume_kw("to") and self._is_any_kw(INTERVAL_UNITS):
                self._advance()

    def _parse_ident_or_call(self, ctes: frozenset[str]) -> None:
        first = self._advance()
        parts: list[Token] = [first]
        has_star = False

        while self._consume_kind("DOT"):
            if self._consume_kind("STAR"):
                has_star = True
                break
            parts.append(self._expect_ident(allow_reserved=True))

        # Function call.
        if self._is_kind("LPAREN"):
            if has_star or len(parts) > 1:
                raise SQLValidationError("Schema-qualified functions are not allowed")
            _check_function_name(parts[0].value)
            self._advance()  # '('
            if self._consume_kind("RPAREN"):
                pass
            elif self._consume_kind("STAR"):
                self._expect_kind("RPAREN", "')'")
            else:
                if not self._consume_kw("all"):
                    self._consume_kw("distinct")
                self._parse_func_arg_list(ctes)
                if self._consume_kw("order"):
                    self._expect_kw("by")
                    self._parse_order_list(ctes)
                self._expect_kind("RPAREN", "')'")

            if self._is_kw("within") and self._is_kw("group", 1):
                self._advance()
                self._advance()
                self._expect_kind("LPAREN", "'('")
                self._expect_kw("order")
                self._expect_kw("by")
                self._parse_order_list(ctes)
                self._expect_kind("RPAREN", "')'")

            if self._consume_kw("filter"):
                self._expect_kind("LPAREN", "'('")
                self._expect_kw("where")
                self._parse_expr(ctes)
                self._expect_kind("RPAREN", "')'")

            if self._consume_kw("over"):
                if self._consume_kind("LPAREN"):
                    self._parse_window_spec(ctes)
                    self._expect_kind("RPAREN", "')'")
                else:
                    self._expect_ident()
            return

        # Column / relation reference (block Postgres row.func & col.func abuse).
        if len(parts) > 3:
            raise SQLValidationError("Identifiers with more than three parts are not allowed")
        if len(parts) == 3:
            if (
                has_star
                or parts[0].value != ALLOWED_SCHEMA
                or parts[1].value not in CANONICAL_VIEWS
                or parts[2].value not in CANONICAL_VIEW_COLUMNS[parts[1].value]
            ):
                raise SQLValidationError(
                    "Three-part identifiers must reference an allowlisted forkops_query view column"
                )
        for attr in parts[1:]:
            if _is_forbidden_function_name(attr.value):
                raise SQLValidationError(f"Disallowed system attribute or function '{attr.raw}'")

    def _parse_window_spec(self, ctes: frozenset[str]) -> None:
        # Optional existing window name before PARTITION BY / ORDER BY / frame.
        tok = self._peek()
        if (
            tok is not None
            and tok.kind in {"IDENT", "QIDENT"}
            and not (tok.kind == "IDENT" and tok.value in {"partition", "order", "rows", "range", "groups"})
        ):
            self._advance()

        if self._consume_kw("partition"):
            self._expect_kw("by")
            self._parse_expr_list(ctes)

        if self._consume_kw("order"):
            self._expect_kw("by")
            self._parse_order_list(ctes)

        if self._is_any_kw(frozenset({"rows", "range", "groups"})):
            self._advance()
            if self._consume_kw("between"):
                self._parse_frame_bound(ctes)
                self._expect_kw("and")
                self._parse_frame_bound(ctes)
            else:
                self._parse_frame_bound(ctes)
            if self._consume_kw("exclude"):
                if self._consume_kw("current"):
                    self._expect_kw("row")
                elif self._consume_kw("group") or self._consume_kw("ties"):
                    pass
                elif self._consume_kw("no"):
                    self._expect_kw("others")
                else:
                    raise SQLValidationError("Invalid window frame EXCLUDE clause")

    def _parse_frame_bound(self, ctes: frozenset[str]) -> None:
        if self._consume_kw("unbounded"):
            if not (self._consume_kw("preceding") or self._consume_kw("following")):
                raise SQLValidationError("Expected PRECEDING or FOLLOWING after UNBOUNDED")
            return
        if self._consume_kw("current"):
            self._expect_kw("row")
            return
        self._parse_expr(ctes)
        if not (self._consume_kw("preceding") or self._consume_kw("following")):
            raise SQLValidationError("Expected PRECEDING or FOLLOWING in window frame bound")

    def _parse_order_list(self, ctes: frozenset[str]) -> None:
        while True:
            self._parse_expr(ctes)
            if self._consume_kw("asc") or self._consume_kw("desc"):
                pass
            elif self._consume_kw("using"):
                tok = self._peek()
                if tok is None or tok.kind != "OP" or tok.value not in {"<", ">"}:
                    raise SQLValidationError("Expected '<' or '>' after ORDER BY ... USING")
                self._advance()
            if self._consume_kw("nulls"):
                if not (self._consume_kw("first") or self._consume_kw("last")):
                    raise SQLValidationError("Expected FIRST or LAST after NULLS")
            if not self._consume_kind("COMMA"):
                break

    def _parse_type_name(self) -> None:
        first = self._expect_ident(allow_reserved=True)
        if self._is_kind("DOT"):
            raise SQLValidationError("Schema-qualified type casts are not allowed")
        base = first.value.lower().lstrip("_")
        if base in FORBIDDEN_TYPE_NAMES or base.startswith("pg_") or base.startswith("reg"):
            raise SQLValidationError(f"Type '{first.raw}' is not allowed in casts")

        # Multi-word SQL standard type names.
        if base == "double" and self._consume_kw("precision"):
            pass
        elif base in {"character", "char", "bit"} and self._consume_kw("varying"):
            pass

        # Optional type modifier, e.g. numeric(12, 2), varchar(50), timestamp(6).
        if self._consume_kind("LPAREN"):
            self._expect_kind("NUMBER", "type modifier number")
            while self._consume_kind("COMMA"):
                self._expect_kind("NUMBER", "type modifier number")
            self._expect_kind("RPAREN", "')'")

        if base in {"timestamp", "time"} and (self._is_kw("with") or self._is_kw("without")):
            self._advance()
            self._expect_kw("time")
            self._expect_kw("zone")

        if base == "interval":
            self._consume_optional_interval_units()

        # Optional array suffixes: text[], int[][].
        while self._consume_kind("LBRACKET"):
            if self._is_kind("NUMBER"):
                self._advance()
            self._expect_kind("RBRACKET", "']'")


def validate_sql(sql_text: str) -> ValidatedQuery:
    """Validate a single read-only SELECT / WITH ... SELECT query over forkops_query views."""
    tokens = tokenize(sql_text)
    if not tokens:
        raise SQLValidationError("SQL query is empty")

    # Allow at most one optional trailing semicolon.
    if tokens[-1].kind == "SEMICOLON":
        tokens = tokens[:-1]
    if not tokens:
        raise SQLValidationError("SQL query is empty")
    if any(tok.kind == "SEMICOLON" for tok in tokens):
        raise SQLValidationError("Multiple SQL statements are not allowed")

    for tok in tokens:
        if tok.kind == "IDENT" and tok.value in FORBIDDEN_KEYWORDS:
            raise SQLValidationError(f"Keyword '{tok.raw.upper()}' is not allowed in read-only queries")

    parser = _Parser(tokens)
    parser.parse()

    params = tuple(parser.params)
    exec_sql = _reconstruct_exec_sql(tokens, has_params=bool(params))
    return ValidatedQuery(
        sql=sql_text.strip(),
        exec_sql=exec_sql,
        parameters=params,
        views=tuple(parser.views),
        ctes=tuple(parser.ctes),
    )


def _validate_param_value(name: str, value: Any, *, allow_sequence: bool = True) -> Any:
    if value is None or isinstance(value, (bool, int, str, date, datetime, UUID)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SQLValidationError(f"Parameter '{name}' must be a finite number")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SQLValidationError(f"Parameter '{name}' must be a finite decimal")
        return value
    if allow_sequence and isinstance(value, (list, tuple)):
        return [_validate_param_value(name, item, allow_sequence=False) for item in value]
    raise SQLValidationError(f"Parameter '{name}' has an unsupported value type")


def validate_parameters(
    validated: ValidatedQuery,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Ensure every %(name)s placeholder is bound and no undeclared or malformed params exist."""
    if params is None:
        provided: dict[str, Any] = {}
    elif isinstance(params, Mapping):
        provided = dict(params)
    else:
        raise SQLValidationError("Query parameters must be a mapping of parameter names to values")

    for key in provided:
        if not isinstance(key, str) or not PARAM_NAME_RE.fullmatch(key):
            raise SQLValidationError("Query parameter names must be valid identifiers")

    expected = set(validated.parameters)
    provided_keys = set(provided)

    missing = sorted(expected - provided_keys)
    if missing:
        raise SQLValidationError(f"Missing required query parameter(s): {', '.join(missing)}")

    extra = sorted(provided_keys - expected)
    if extra:
        raise SQLValidationError(f"Undeclared query parameter(s): {', '.join(extra)}")

    return {key: _validate_param_value(key, provided[key]) for key in validated.parameters}


def _sanitize_json_value(value: Any) -> Any:
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if isinstance(value, Decimal):
        if value.is_nan() or value.is_infinite():
            return None
        num = float(value)
        return None if not math.isfinite(num) else num
    if isinstance(value, dict):
        return {str(k): _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(v) for v in value]
    return value


def _format_range_bound(bound: Any) -> str:
    if bound is None:
        return ""
    if isinstance(bound, (datetime, date, time)):
        return bound.isoformat()
    return str(bound)


def _format_pg_range(value: Range[Any]) -> str:
    if value.isempty:
        return "empty"
    left = "[" if value.lower_inc else "("
    right = "]" if value.upper_inc else ")"
    return f"{left}{_format_range_bound(value.lower)},{_format_range_bound(value.upper)}{right}"


def _json_default(value: Any) -> Any:
    if isinstance(value, Range):
        return _format_pg_range(value)
    if isinstance(value, Decimal):
        if value.is_nan() or value.is_infinite():
            return None
        num = float(value)
        return None if not math.isfinite(num) else num
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError("Unsupported query result value")


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    sanitized = _sanitize_json_value(dict(row))
    return json.loads(json.dumps(sanitized, default=_json_default, allow_nan=False))


def _coerce_specs(
    queries: Sequence[QuerySpec | Mapping[str, Any]],
    *,
    max_queries: int = MAX_QUERIES_PER_BATCH,
) -> list[QuerySpec]:
    if not isinstance(queries, Sequence) or isinstance(queries, (str, bytes)):
        raise SQLValidationError("Queries must be a list of query specifications")
    if not queries:
        raise SQLValidationError("At least one SQL query is required")
    if max_queries < 1 or max_queries > MAX_PACKAGE_QUERIES:
        raise SQLValidationError(f"max_queries must be between 1 and {MAX_PACKAGE_QUERIES}")
    if len(queries) > max_queries:
        raise SQLQueryLimitError(f"Query batch exceeds maximum of {max_queries} queries")

    specs: list[QuerySpec] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(queries):
        if isinstance(item, QuerySpec):
            spec = item
        elif isinstance(item, Mapping):
            name = item.get("name", f"query_{idx + 1}")
            raw_sql = item.get("sql")
            raw_params = item.get("params")
            if not isinstance(name, str) or not name.strip():
                raise SQLValidationError("Each query must have a non-empty name")
            if not isinstance(raw_sql, str):
                raise SQLValidationError(f"Query '{name}' must provide a SQL string")
            spec = QuerySpec(name=name.strip(), sql=raw_sql, params=raw_params)
        else:
            raise SQLValidationError("Each query specification must be a QuerySpec or mapping")
        if spec.name in seen_names:
            raise SQLValidationError(f"Duplicate query name '{spec.name}' in batch")
        seen_names.add(spec.name)
        specs.append(spec)
    return specs


_MISSING_COL_RE = re.compile(
    r'column\s+(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?"?([a-zA-Z_][a-zA-Z0-9_]*)"?\s+does not exist',
    re.IGNORECASE,
)
_AMBIGUOUS_COL_RE = re.compile(
    r'column\s+reference\s+"?([a-zA-Z_][a-zA-Z0-9_]*)"?\s+is\s+ambiguous',
    re.IGNORECASE,
)


def _extract_safe_column_token(exc: Exception, pattern: re.Pattern[str]) -> str | None:
    diag = getattr(exc, "diag", None)
    diag_col = getattr(diag, "column_name", None) if diag is not None else None
    if isinstance(diag_col, str) and PARAM_NAME_RE.fullmatch(diag_col):
        return diag_col
    match = pattern.search(str(exc))
    if match:
        candidate = match.group(1)
        if PARAM_NAME_RE.fullmatch(candidate):
            return candidate
    return None


def _suggest_view_columns(missing_col: str, views: Sequence[str] = ()) -> list[str]:
    target_views = [v for v in views if v in CANONICAL_VIEW_COLUMNS] or list(CANONICAL_VIEW_COLUMNS.keys())
    candidates: list[str] = []
    seen: set[str] = set()
    for vname in target_views:
        for cname in CANONICAL_VIEW_COLUMNS[vname]:
            if cname not in seen:
                seen.add(cname)
                candidates.append(cname)
    if not candidates:
        return []

    matches = difflib.get_close_matches(missing_col, candidates, n=3, cutoff=0.5)
    if not matches:
        lowered_map = {c.lower(): c for c in candidates}
        lower_matches = difflib.get_close_matches(missing_col.lower(), list(lowered_map.keys()), n=3, cutoff=0.5)
        matches = [lowered_map[m] for m in lower_matches]
    return matches


def _make_exec_error(
    *,
    code: str,
    query_name: str | None,
    message: str,
    hint: str = "",
    retryable: bool = False,
) -> SQLExecutionError:
    return SQLExecutionError(
        message,
        diagnostic={
            "code": code,
            "query_name": query_name,
            "message": message,
            "hint": hint,
            "retryable": retryable,
        },
    )


def _safe_execution_error(
    exc: Exception,
    *,
    query_name: str | None = None,
    views: Sequence[str] = (),
) -> SQLExecutionError:
    """Map database failures to safe diagnostics without leaking DSNs, credentials, or internals."""
    label = f"Query '{query_name}'" if query_name else "Query"

    if isinstance(exc, psycopg.errors.QueryCanceled):
        return _make_exec_error(
            code="query_timeout",
            query_name=query_name,
            message=f"{label} exceeded the {STATEMENT_TIMEOUT_MS}ms execution timeout; add narrower filters or aggregations",
            hint="Narrow the date range, add WHERE filters, or pre-aggregate rows before joining.",
            retryable=True,
        )
    if isinstance(exc, psycopg.errors.LockNotAvailable):
        return _make_exec_error(
            code="lock_timeout",
            query_name=query_name,
            message=f"{label} timed out waiting for a database lock; retry shortly",
            hint="Retry shortly after concurrent sync or background writes finish.",
            retryable=True,
        )
    if isinstance(exc, psycopg.errors.ReadOnlySqlTransaction):
        return _make_exec_error(
            code="read_only_violation",
            query_name=query_name,
            message="Read-only query transaction rejected a write operation",
            hint="Package queries are strictly read-only SELECT statements over forkops_query views.",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return _make_exec_error(
            code="insufficient_privilege",
            query_name=query_name,
            message=f"{label} denied by read-only view permissions",
            hint="Query only canonical forkops_query.* views; internal tables are inaccessible.",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.UndefinedTable):
        return _make_exec_error(
            code="undefined_table",
            query_name=query_name,
            message=f"{label} referenced an unavailable view",
            hint="Call inspect_workspace to verify available forkops_query views.",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.UndefinedColumn):
        missing_col = _extract_safe_column_token(exc, _MISSING_COL_RE)
        if missing_col:
            suggestions = _suggest_view_columns(missing_col, views=views)
            if suggestions:
                sug_text = ", ".join(f"'{s}'" for s in suggestions)
                return _make_exec_error(
                    code="undefined_column",
                    query_name=query_name,
                    message=f"{label} referenced unknown column '{missing_col}'. Did you mean {sug_text}?",
                    hint=f"Replace '{missing_col}' with {sug_text}, or call inspect_workspace to verify view columns.",
                    retryable=False,
                )
            return _make_exec_error(
                code="undefined_column",
                query_name=query_name,
                message=f"{label} referenced unknown column '{missing_col}'; call inspect_workspace to verify view columns",
                hint="Call inspect_workspace to inspect valid columns on forkops_query views.",
                retryable=False,
            )
        return _make_exec_error(
            code="undefined_column",
            query_name=query_name,
            message=f"{label} referenced an unknown column; call inspect_workspace to verify view columns",
            hint="Call inspect_workspace to inspect valid columns on forkops_query views.",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.DivisionByZero):
        return _make_exec_error(
            code="division_by_zero",
            query_name=query_name,
            message=f"{label} failed with division by zero",
            hint="Wrap denominators in NULLIF(expr, 0) (for example: numerator / NULLIF(denominator, 0)).",
            retryable=False,
        )
    if isinstance(
        exc,
        (
            psycopg.errors.InvalidTextRepresentation,
            psycopg.errors.DatatypeMismatch,
            psycopg.errors.InvalidDatetimeFormat,
            psycopg.errors.InvalidCharacterValueForCast,
            psycopg.errors.NumericValueOutOfRange,
        ),
    ):
        return _make_exec_error(
            code="type_mismatch",
            query_name=query_name,
            message=f"{label} failed SQL type cast or type checks; review column types and explicit casts",
            hint="Use explicit casts with NULLIF (e.g. NULLIF(col, '')::numeric or ::date) and verify operand types.",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.AmbiguousColumn):
        ambig_col = _extract_safe_column_token(exc, _AMBIGUOUS_COL_RE)
        col_part = f" '{ambig_col}'" if ambig_col else ""
        return _make_exec_error(
            code="ambiguous_column",
            query_name=query_name,
            message=f"{label} has an ambiguous column reference{col_part}",
            hint="Qualify the column with a table or CTE alias (for example: d.hubspot_id).",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.UndefinedFunction):
        return _make_exec_error(
            code="undefined_function",
            query_name=query_name,
            message=f"{label} called an unknown function or mismatched operator types",
            hint="Check PostgreSQL function signatures and cast operands explicitly (e.g. ::text or ::numeric).",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.GroupingError):
        return _make_exec_error(
            code="grouping_error",
            query_name=query_name,
            message=f"{label} has a GROUP BY or aggregate expression error",
            hint="Include every non-aggregated SELECT/ORDER BY column in GROUP BY or wrap it in an aggregate.",
            retryable=False,
        )
    if isinstance(exc, psycopg.errors.SyntaxError):
        return _make_exec_error(
            code="syntax_error",
            query_name=query_name,
            message=f"{label} failed SQL syntax parsing",
            hint="Review SQL syntax, commas, parentheses, and parameter placeholders.",
            retryable=False,
        )
    return _make_exec_error(
        code="execution_error",
        query_name=query_name,
        message="Read-only SQL query execution failed",
        hint="Review SQL syntax and filters; retry if transient.",
        retryable=False,
    )


def _transaction_is_idle(conn: Any) -> bool:
    info = getattr(conn, "info", None)
    status = getattr(info, "transaction_status", None)
    return status == TransactionStatus.IDLE


def _conn_is_intact(conn: Any) -> bool:
    if getattr(conn, "closed", False):
        return False
    info = getattr(conn, "info", None)
    status = getattr(info, "transaction_status", None)
    return status != TransactionStatus.UNKNOWN


def _rollback_savepoint(conn: Any, sp_ident: sql.Identifier) -> bool:
    """Attempt ROLLBACK TO + RELEASE SAVEPOINT. Returns False if connection is broken."""
    if not _conn_is_intact(conn):
        return False
    try:
        conn.execute(sql.SQL("ROLLBACK TO SAVEPOINT {}").format(sp_ident))
        conn.execute(sql.SQL("RELEASE SAVEPOINT {}").format(sp_ident))
        return True
    except psycopg.Error:
        return False


def normalize_row_scope(row_scope: Mapping[str, Any] | None) -> dict[str, str]:
    """Validate and normalize optional Postgres-enforced viewer row scope filters."""
    if not row_scope:
        return {}
    if not isinstance(row_scope, Mapping):
        raise SQLValidationError("row_scope must be an object mapping scope keys to string values")
    extra = sorted(set(row_scope.keys()) - ROW_SCOPE_KEYS)
    if extra:
        raise SQLValidationError(f"Unsupported row_scope key(s): {', '.join(extra)}")
    clean: dict[str, str] = {}
    for key, val in row_scope.items():
        if val is None:
            continue
        if not isinstance(val, str):
            raise SQLValidationError(f"row_scope.{key} must be a string")
        text = val.strip()
        if not text:
            continue
        if len(text) > 320 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise SQLValidationError(f"row_scope.{key} contains invalid characters or exceeds length limit")
        clean[key] = text.lower() if key == "owner_email" else text
    return clean


_AS_OF_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)
_AS_OF_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:\s*(?:[Zz]|[+-]\d{2}(?::?\d{2})?))?$",
    re.ASCII,
)


def normalize_as_of_date(value: str | date | datetime | None) -> str | None:
    """Validate and normalize an optional transaction-local `forkops.as_of_date` value.

    Returns:
      - ``None`` when ``value`` is ``None`` (caller leaves any pre-set `SET LOCAL forkops.as_of_date` intact).
      - ``""`` when ``value`` is an explicit empty/blank string (resets `forkops.as_of_date` to default `now()`).
      - Normalized ISO date (`YYYY-MM-DD`) or ISO timestamp/timestamptz string.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        raise SQLValidationError("as_of_date must be an ISO date (YYYY-MM-DD), ISO timestamptz, date, or datetime")
    text = value.strip()
    if not text:
        return ""
    if len(text) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise SQLValidationError("as_of_date contains invalid characters or exceeds length limit")
    if _AS_OF_DATE_RE.fullmatch(text):
        try:
            date.fromisoformat(text)
        except ValueError:
            raise SQLValidationError(f"Invalid calendar date for as_of_date: {text!r}") from None
        return text
    if _AS_OF_TS_RE.fullmatch(text):
        probe = re.sub(r"\s+([Zz]|[+-]\d{2}(?::?\d{2})?)$", r"\1", text)
        if probe.endswith(("Z", "z")):
            probe = probe[:-1] + "+00:00"
        elif re.search(r"[+-]\d{2}$", probe):
            probe = probe + ":00"
        try:
            datetime.fromisoformat(probe)
        except ValueError:
            raise SQLValidationError(f"Invalid timestamp for as_of_date: {text!r}") from None
        return text
    raise SQLValidationError(
        "as_of_date must be an ISO date (YYYY-MM-DD) or ISO-8601 timestamp/timestamptz"
    )


def execute_queries(
    reader: Reader,
    queries: Sequence[QuerySpec | Mapping[str, Any]],
    *,
    max_rows_per_query: int = MAX_ROWS_PER_QUERY,
    max_combined_bytes: int = MAX_COMBINED_BYTES,
    require_read_only: bool = True,
    row_scope: Mapping[str, Any] | None = None,
    as_of_date: str | date | datetime | None = None,
    isolate_errors: bool = False,
    max_queries: int = MAX_QUERIES_PER_BATCH,
) -> list[QueryResult]:
    """Validate and execute a batch of read-only queries under forkops_package_reader guardrails."""
    if max_rows_per_query < 1 or max_rows_per_query > MAX_ROWS_PER_QUERY:
        raise SQLValidationError(f"max_rows_per_query must be between 1 and {MAX_ROWS_PER_QUERY}")
    if max_combined_bytes < 1 or max_combined_bytes > MAX_COMBINED_BYTES:
        raise SQLValidationError(f"max_combined_bytes must be between 1 and {MAX_COMBINED_BYTES}")

    as_of_val = normalize_as_of_date(as_of_date)
    merged_scope: dict[str, Any] = {}
    reader_scope = getattr(reader, "row_scope", None)
    if isinstance(reader_scope, Mapping):
        merged_scope.update(reader_scope)
    if row_scope is not None:
        merged_scope.update(row_scope)
    scope_vals = normalize_row_scope(merged_scope or None)
    specs = _coerce_specs(queries, max_queries=max_queries)
    prepared: list[tuple[QuerySpec, ValidatedQuery, dict[str, Any]]] = []
    for spec in specs:
        validated = validate_sql(spec.sql)
        bound = validate_parameters(validated, spec.params)
        prepared.append((spec, validated, bound))

    try:
        team_uuid = UUID(str(reader.team_id))
    except (ValueError, TypeError):
        raise SQLValidationError("A valid workspace team_id UUID is required") from None

    conn = reader.conn
    was_idle = _transaction_is_idle(conn)
    results: list[QueryResult] = []
    combined_bytes = 2  # JSON envelope overhead '[]'

    try:
        # force_rollback=True on the inner transaction/savepoint guarantees both
        # zero side effects and atomic restoration of SET LOCAL role/search_path/GUC/timeouts.
        with conn.transaction(force_rollback=True):
            if was_idle:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            else:
                row = conn.execute("SHOW transaction_read_only").fetchone()
                read_only_val = (
                    row["transaction_read_only"]
                    if isinstance(row, Mapping)
                    else (row[0] if row else None)
                )
                if str(read_only_val).lower() != "on":
                    if require_read_only:
                        raise SQLExecutionError("Query execution requires a read-only transaction")

            conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_MS}ms'")
            conn.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'")
            conn.execute("SET LOCAL standard_conforming_strings = on")
            conn.execute(f"SET LOCAL work_mem = '{WORK_MEM_LIMIT}'")
            # `temp_file_limit` is a PostgreSQL SUSET parameter (unless explicitly granted via
            # `GRANT SET ON PARAMETER temp_file_limit` on PG 15+); apply when permitted without
            # failing least-privilege NOSUPERUSER runtime roles (`forkops_mcp_server`).
            conn.execute("SAVEPOINT forkops_temp_file_limit")
            try:
                conn.execute(f"SET LOCAL temp_file_limit = '{TEMP_FILE_LIMIT}'")
            except psycopg.errors.InsufficientPrivilege:
                conn.execute("ROLLBACK TO SAVEPOINT forkops_temp_file_limit")
            finally:
                conn.execute("RELEASE SAVEPOINT forkops_temp_file_limit")
            if getattr(reader, "enforce_user_rls", False):
                conn.execute("RESET ROLE")
            conn.execute(sql.SQL("SET LOCAL search_path = {}").format(sql.Identifier(ALLOWED_SCHEMA)))
            actor_role_val = str(getattr(reader, "actor_role", None) or "viewer").strip().lower()
            if actor_role_val not in {"owner", "member", "viewer"}:
                actor_role_val = "viewer"
            actor_email_val = str(getattr(reader, "actor_email", None) or "").strip().lower()
            reader_user_id = getattr(reader, "user_id", None)
            user_id_val = str(UUID(str(reader_user_id))) if reader_user_id is not None else ""
            set_user_id_guc = bool(getattr(reader, "permission_aware_sync", False) or reader_user_id is not None)

            def _pin_guardrail_gucs() -> None:
                conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(team_uuid))))
                conn.execute(sql.SQL("SET LOCAL forkops.actor_role = {}").format(sql.Literal(actor_role_val)))
                conn.execute(sql.SQL("SET LOCAL forkops.actor_email = {}").format(sql.Literal(actor_email_val)))
                conn.execute(sql.SQL("SET LOCAL forkops.actor_user_id = {}").format(sql.Literal(user_id_val)))
                if set_user_id_guc:
                    conn.execute(sql.SQL("SET LOCAL forkops.user_id = {}").format(sql.Literal(user_id_val)))
                conn.execute(
                    sql.SQL("SET LOCAL forkops.scope_owner_email = {}").format(
                        sql.Literal(scope_vals.get("owner_email", ""))
                    )
                )
                conn.execute(
                    sql.SQL("SET LOCAL forkops.scope_segment = {}").format(
                        sql.Literal(scope_vals.get("segment", ""))
                    )
                )
                conn.execute(
                    sql.SQL("SET LOCAL forkops.scope_pipeline_id = {}").format(
                        sql.Literal(scope_vals.get("pipeline_id", ""))
                    )
                )
                if as_of_val is not None:
                    conn.execute(
                        sql.SQL("SET LOCAL forkops.as_of_date = {}").format(sql.Literal(as_of_val))
                    )

            _pin_guardrail_gucs()
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(READER_ROLE)))

            batch_deadline = perf_counter() + BATCH_DEADLINE_SECONDS
            for idx, (spec, validated, bound) in enumerate(prepared):
                if idx > 0 and perf_counter() >= batch_deadline:
                    timeout_diag = {
                        "code": "query_timeout",
                        "query_name": spec.name,
                        "message": f"Query '{spec.name}' skipped because the package batch exceeded its {int(BATCH_DEADLINE_SECONDS)}s execution budget.",
                        "hint": "Reduce the number of queries per view or add narrower filters.",
                        "retryable": True,
                    }
                    if not isolate_errors:
                        raise SQLExecutionError(timeout_diag["message"], diagnostic=timeout_diag)
                    results.append(QueryResult(
                        name=spec.name,
                        columns=[],
                        rows=[],
                        row_count=0,
                        column_types=[],
                        truncated=False,
                        lineage_col=None,
                        execution_ms=0.0,
                        error=timeout_diag,
                    ))
                    continue
                # Defense-in-depth: re-pin all forkops.* scoping GUCs before every query in the batch.
                _pin_guardrail_gucs()
                sp_ident = sql.Identifier(f"q_{idx}")
                t0 = perf_counter()
                conn.execute(sql.SQL("SAVEPOINT {}").format(sp_ident))
                cur = None
                try:
                    # F-17: Use a server-side portal cursor so PostgreSQL never materializes
                    # or transfers more than (max_rows_per_query + 1) rows over the wire.
                    cur = conn.cursor(name=f"forkops_q_{idx}")
                    cur.itersize = max_rows_per_query + 1
                    if validated.parameters:
                        cur.execute(validated.exec_sql, bound)
                    else:
                        cur.execute(validated.exec_sql)

                    raw_rows = cur.fetchmany(max_rows_per_query + 1)
                    if len(raw_rows) > max_rows_per_query:
                        raise SQLQueryLimitError(
                            f"Query '{spec.name}' exceeded the {max_rows_per_query}-row limit; "
                            "add aggregations or narrower filters"
                        )

                    desc_list = cur.description or ()
                    columns = [desc.name for desc in desc_list]
                    column_types = [_pg_type_name(getattr(desc, "type_code", None)) for desc in desc_list]
                    normalized_rows = [_normalize_row(r) for r in raw_rows]
                    if not columns and normalized_rows:
                        columns = list(normalized_rows[0].keys())
                        column_types = ["unknown"] * len(columns)

                    encoded_size = len(
                        json.dumps(
                            {"name": spec.name, "columns": columns, "rows": normalized_rows},
                            allow_nan=False,
                        ).encode("utf-8")
                    )
                    if combined_bytes + encoded_size + 1 > max_combined_bytes:
                        raise SQLQueryLimitError(
                            f"Combined query results exceeded the {max_combined_bytes // (1024 * 1024)} MB JSON limit; "
                            "reduce row counts or selected columns"
                        )
                    combined_bytes += encoded_size + 1
                    cur.close()
                    cur = None
                    conn.execute(sql.SQL("RELEASE SAVEPOINT {}").format(sp_ident))
                    elapsed_ms = (perf_counter() - t0) * 1000.0
                    lineage_col = (
                        "hubspot_id"
                        if "hubspot_id" in columns
                        else ("deal_ids" if "deal_ids" in columns else None)
                    )
                    results.append(QueryResult(
                        name=spec.name,
                        columns=columns,
                        rows=normalized_rows,
                        row_count=len(normalized_rows),
                        column_types=column_types,
                        truncated=False,
                        lineage_col=lineage_col,
                        execution_ms=elapsed_ms,
                        error=None,
                    ))
                except SQLQueryLimitError as limit_exc:
                    _rollback_savepoint(conn, sp_ident)
                    if not isolate_errors:
                        raise
                    elapsed_ms = (perf_counter() - t0) * 1000.0
                    results.append(QueryResult(
                        name=spec.name,
                        columns=[],
                        rows=[],
                        row_count=0,
                        column_types=[],
                        truncated=False,
                        lineage_col=None,
                        execution_ms=elapsed_ms,
                        error={
                            "code": "query_limit_exceeded",
                            "query_name": spec.name,
                            "message": str(limit_exc),
                            "hint": "Add aggregations, narrower filters, or a smaller LIMIT.",
                            "retryable": False,
                        },
                    ))
                except (TypeError, ValueError):
                    intact = _rollback_savepoint(conn, sp_ident)
                    if not isolate_errors or not intact:
                        raise SQLExecutionError(
                            f"Query '{spec.name}' returned non-JSON-serializable values"
                        ) from None
                    elapsed_ms = (perf_counter() - t0) * 1000.0
                    results.append(QueryResult(
                        name=spec.name,
                        columns=[],
                        rows=[],
                        row_count=0,
                        column_types=[],
                        truncated=False,
                        lineage_col=None,
                        execution_ms=elapsed_ms,
                        error={
                            "code": "unsupported_result_type",
                            "query_name": spec.name,
                            "message": f"Query '{spec.name}' returned values that cannot be serialized to JSON.",
                            "hint": "Cast binary, range, or custom Postgres types to text or standard numeric/JSON types in SQL.",
                            "retryable": False,
                        },
                    ))
                except psycopg.Error as exc:
                    intact = _rollback_savepoint(conn, sp_ident)
                    safe_err = _safe_execution_error(exc, query_name=spec.name, views=validated.views)
                    if not isolate_errors or not intact:
                        raise safe_err from None
                    elapsed_ms = (perf_counter() - t0) * 1000.0
                    results.append(QueryResult(
                        name=spec.name,
                        columns=[],
                        rows=[],
                        row_count=0,
                        column_types=[],
                        truncated=False,
                        lineage_col=None,
                        execution_ms=elapsed_ms,
                        error=safe_err.diagnostic,
                    ))
    except QueryError:
        raise
    except psycopg.Error as exc:
        raise _safe_execution_error(exc) from None
    except Exception:
        raise SQLExecutionError("Read-only SQL query execution failed") from None

    return results


def execute_query(
    reader: Reader,
    sql_text: str,
    params: Mapping[str, Any] | None = None,
    *,
    name: str = "query_1",
    max_rows: int = MAX_ROWS_PER_QUERY,
    max_bytes: int = MAX_COMBINED_BYTES,
    require_read_only: bool = True,
    row_scope: Mapping[str, Any] | None = None,
    as_of_date: str | date | datetime | None = None,
) -> QueryResult:
    """Validate and execute a single read-only SQL query."""
    return execute_queries(
        reader,
        [QuerySpec(name=name, sql=sql_text, params=params)],
        max_rows_per_query=max_rows,
        max_combined_bytes=max_bytes,
        require_read_only=require_read_only,
        row_scope=row_scope,
        as_of_date=as_of_date,
    )[0]


def execute_datasets(
    reader: Reader,
    queries: Sequence[QuerySpec | Mapping[str, Any]],
    *,
    max_rows_per_query: int = MAX_ROWS_PER_QUERY,
    max_combined_bytes: int = MAX_COMBINED_BYTES,
    require_read_only: bool = True,
    row_scope: Mapping[str, Any] | None = None,
    as_of_date: str | date | datetime | None = None,
    max_queries: int = MAX_PACKAGE_QUERIES,
) -> dict[str, dict[str, Any]]:
    """Execute queries with per-query SAVEPOINT fault isolation and return canonical dataset envelopes."""
    results = execute_queries(
        reader,
        queries,
        max_rows_per_query=max_rows_per_query,
        max_combined_bytes=max_combined_bytes,
        require_read_only=require_read_only,
        row_scope=row_scope,
        as_of_date=as_of_date,
        isolate_errors=True,
        max_queries=max_queries,
    )
    return {res.name: res.to_dataset_envelope() for res in results}


def run_readonly_queries(
    database_url: str,
    team_id: UUID,
    queries: Sequence[QuerySpec | Mapping[str, Any]],
    *,
    max_rows_per_query: int = MAX_ROWS_PER_QUERY,
    max_combined_bytes: int = MAX_COMBINED_BYTES,
    as_of_date: str | date | datetime | None = None,
    isolate_errors: bool = False,
    max_queries: int = MAX_QUERIES_PER_BATCH,
) -> list[QueryResult]:
    """Open a fresh READ ONLY REPEATABLE READ connection and execute validated queries."""
    # Validate AST + params before opening a database connection.
    normalize_as_of_date(as_of_date)
    specs = _coerce_specs(queries, max_queries=max_queries)
    for spec in specs:
        validated = validate_sql(spec.sql)
        validate_parameters(validated, spec.params)

    try:
        with connect_postgres(
            database_url,
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=15,
            prepare_threshold=None,
        ) as conn:
            conn.read_only = True
            conn.isolation_level = IsolationLevel.REPEATABLE_READ
            with conn.transaction():
                return execute_queries(
                    Reader(conn, team_id),
                    specs,
                    max_rows_per_query=max_rows_per_query,
                    max_combined_bytes=max_combined_bytes,
                    require_read_only=True,
                    as_of_date=as_of_date,
                    isolate_errors=isolate_errors,
                    max_queries=max_queries,
                )
    except QueryError:
        raise
    except psycopg.Error as exc:
        raise _safe_execution_error(exc) from None
    except Exception:
        raise SQLExecutionError("Read-only SQL query execution failed") from None
