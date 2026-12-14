"""Vanilla PostgreSQL 16+ database primitives, Pool, Reader, Store, and SQL AST Guard."""

from .migrate import apply_core_schema, core_schema_sql, migrate_database
from .pool import ConnectionPool, configured_pool_max_size
from .reader import QueryError, Reader, read_store
from .sql_query import (
    ALLOWED_SCHEMA,
    CANONICAL_VIEWS,
    READER_ROLE,
    QueryResult,
    QuerySpec,
    SQLExecutionError,
    SQLQueryLimitError,
    SQLValidationError,
    ValidatedQuery,
    execute_datasets,
    execute_queries,
    execute_query,
    validate_parameters,
    validate_sql,
)
from .store import Store, SyncInProgress, WorkspaceCollision

__all__ = [
    "ALLOWED_SCHEMA",
    "CANONICAL_VIEWS",
    "ConnectionPool",
    "QueryError",
    "QueryResult",
    "QuerySpec",
    "READER_ROLE",
    "Reader",
    "SQLExecutionError",
    "SQLQueryLimitError",
    "SQLValidationError",
    "Store",
    "SyncInProgress",
    "ValidatedQuery",
    "WorkspaceCollision",
    "apply_core_schema",
    "configured_pool_max_size",
    "core_schema_sql",
    "execute_datasets",
    "execute_queries",
    "execute_query",
    "migrate_database",
    "read_store",
    "validate_parameters",
    "validate_sql",
]
