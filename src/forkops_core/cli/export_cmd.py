"""`forkops export` — zero-lock-in data & lossless Git package exit (`sql` or optional `parquet`)."""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import sql
from psycopg.rows import dict_row

from forkops_core import ABI_VERSION
from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID
from forkops_core.observability.db_tls import connect_postgres
from forkops_core.packages.compiler import spec_to_dir
from forkops_core.packages.store import PackageStore
from forkops_core.time import utcnow

EXPORT_TABLES: tuple[str, ...] = (
    "deal_versions",
    "snapshots",
    "snapshot_deals",
    "goal_versions",
    "goal_version_rows",
    "goal_active",
    "snapshot_goal_rows",
    "forecast_submissions",
)

# Postgres GENERATED ALWAYS columns cannot be supplied in SQL INSERT statements.
_GENERATED_COLUMNS: dict[str, frozenset[str]] = {
    "deal_versions": frozenset({"valid_during"}),
}


def _reject_nul_recursive(value: Any) -> None:
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL byte (\\x00) is not allowed in SQL literal")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            _reject_nul_recursive(k)
            _reject_nul_recursive(v)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _reject_nul_recursive(item)


def _quote_sql_string(raw: str) -> str:
    if "\x00" in raw:
        raise ValueError("NUL byte (\\x00) is not allowed in SQL literal")
    if "\\" in raw or "\r" in raw or "\n" in raw:
        escaped = (
            raw.replace("\\", "\\\\")
            .replace("'", "''")
            .replace("\r", "\\r")
            .replace("\n", "\\n")
        )
        return f"E'{escaped}'"
    return "'" + raw.replace("'", "''") + "'"


def _quote_ident(ident: str) -> str:
    if not isinstance(ident, str) or not ident or "\x00" in ident:
        raise ValueError(f"Invalid SQL identifier: {ident!r}")
    return '"' + ident.replace('"', '""') + '"'


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float value {value!r} cannot be serialized as a SQL literal")
        return repr(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite Decimal value {value!r} cannot be serialized as a SQL literal")
        return str(value)
    if isinstance(value, (datetime, date)):
        return _quote_sql_string(value.isoformat())
    if isinstance(value, UUID):
        return "'" + str(value) + "'"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"'\\x{bytes(value).hex()}'::bytea"
    if isinstance(value, (dict, list)):
        _reject_nul_recursive(value)
        raw = json.dumps(value, default=str, ensure_ascii=False, allow_nan=False)
        if "\x00" in raw or "\\u0000" in raw.lower():
            raise ValueError("NUL byte (\\x00) is not allowed in SQL JSONB literal")
        return _quote_sql_string(raw) + "::jsonb"
    return _quote_sql_string(str(value))


def _chmod_safe(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _write_sql_table(path: Path, table: str, rows: list[dict[str, Any]]) -> None:
    skip_cols = _GENERATED_COLUMNS.get(table, frozenset())
    table_ident = _quote_ident(table)
    lines = [
        f"-- ForkOps Core zero-lock-in export: public.{table} ({len(rows)} rows)",
        "SET standard_conforming_strings = on;",
    ]
    for row in rows:
        cols = [c for c in row.keys() if c not in skip_cols]
        col_sql = ", ".join(_quote_ident(c) for c in cols)
        val_sql = ", ".join(_sql_literal(row[c]) for c in cols)
        lines.append(f"INSERT INTO public.{table_ident} ({col_sql}) VALUES ({val_sql}) ON CONFLICT DO NOTHING;")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    _chmod_safe(path, 0o600)


def _write_parquet_table(path: Path, rows: list[dict[str, Any]]) -> None:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise RuntimeError(
            "Parquet export requires optional extra `[export]`: pip install 'forkops-core[export]'"
        ) from None
    normalized = [
        {
            k: (
                json.dumps(v, default=str)
                if isinstance(v, (dict, list))
                else (
                    v
                    if v is None or isinstance(v, (str, int, float, bool))
                    else str(v)
                )
            )
            for k, v in row.items()
        }
        for row in rows
    ]
    tbl = pa.Table.from_pylist(normalized) if normalized else pa.table({})
    pq.write_table(tbl, path)
    _chmod_safe(path, 0o600)


def run_export(
    *,
    out_dir: Path | str = "./export",
    fmt: str = "sql",
    database_url: str | None = None,
    team_id: UUID | None = None,
    stream: Any = None,
) -> int:
    """Export all workspace packages as lossless Git dirs + snapshots/goals/forecasts as SQL or Parquet."""
    out = stream or sys.stdout
    fmt_clean = fmt.strip().lower()
    if fmt_clean not in {"sql", "parquet"}:
        print("Error: --format must be 'sql' or 'parquet'.", file=sys.stderr)
        return 2

    db_url = (database_url or os.environ.get("DATABASE_URL") or "").strip()
    if not db_url:
        print("Error: --database-url or DATABASE_URL is required for `forkops export`.", file=sys.stderr)
        return 2

    tid = team_id or UUID(os.environ.get("FORKOPS_TEAM_ID") or str(DEFAULT_LOCAL_TEAM_ID))
    root = Path(out_dir).resolve()
    pkgs_dir = root / "packages"
    data_dir = root / "data"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    pkgs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _chmod_safe(root, 0o700)
    _chmod_safe(pkgs_dir, 0o700)
    _chmod_safe(data_dir, 0o700)

    exported_pkgs: list[str] = []
    exported_tables: dict[str, int] = {}

    with connect_postgres(db_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(tid))))))

            store = PackageStore(conn, tid)
            for p in store.list_packages(include_archived=True):
                slug = str(p["package_name"])
                ver = store.get_version(slug, p["active_version"])
                if ver is None:
                    continue
                spec_to_dir(
                    dict(ver["definition"]),
                    name=slug,
                    version=str(ver["version"]),
                    out_dir=pkgs_dir / slug,
                    context_yaml=ver.get("context_yaml"),
                    lock_manifest=dict(ver.get("lock_manifest") or {}),
                )
                exported_pkgs.append(f"{slug}@{ver['version']}")

            for table in EXPORT_TABLES:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        sql.SQL("SELECT * FROM public.{} WHERE team_id = %s").format(sql.Identifier(table)),
                        (tid,),
                    ).fetchall()
                ]
                exported_tables[table] = len(rows)
                if fmt_clean == "sql":
                    _write_sql_table(data_dir / f"{table}.sql", table, rows)
                else:
                    try:
                        _write_parquet_table(data_dir / f"{table}.parquet", rows)
                    except RuntimeError as exc:
                        print(f"Error: {exc}", file=sys.stderr)
                        return 2

    manifest = {
        "schema_version": 1,
        "core_abi": ABI_VERSION,
        "team_id": str(tid),
        "exported_at": utcnow().isoformat(),
        "format": fmt_clean,
        "packages": exported_pkgs,
        "tables": exported_tables,
    }
    manifest_path = root / "manifest.json"
    fd = os.open(str(manifest_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(manifest, indent=2) + "\n")
    _chmod_safe(manifest_path, 0o600)
    print(
        f"Exported {len(exported_pkgs)} package(s) and {sum(exported_tables.values())} rows "
        f"across {len(EXPORT_TABLES)} tables ({fmt_clean}) to {root}",
        file=out,
    )
    return 0
