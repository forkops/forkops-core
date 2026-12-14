"""Shared offline & disposable vanilla PostgreSQL 16+ test fixtures for ForkOps Core."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from forkops_core.db.migrate import apply_core_schema


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_ephemeral_postgres(tmp_dir: Path) -> tuple[str, Path]:
    initdb = shutil.which("initdb")
    pg_ctl = shutil.which("pg_ctl")
    if not initdb or not pg_ctl:
        pytest.skip(
            "Set TEST_DATABASE_URL to a disposable forkops_test Postgres 16+ database "
            "(or install local initdb/pg_ctl for automatic ephemeral Postgres testing)."
        )

    data_dir = tmp_dir / "pgdata"
    sock_dir = tmp_dir / "pgsock"
    sock_dir.mkdir(parents=True, exist_ok=True)
    log_file = tmp_dir / "postgres.log"
    port = _find_free_port()

    subprocess.run(
        [
            initdb,
            "-D",
            str(data_dir),
            "-U",
            "forkops_test_owner",
            "--auth=trust",
            "--encoding=UTF8",
            "--locale=C",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            pg_ctl,
            "-D",
            str(data_dir),
            "-l",
            str(log_file),
            "-o",
            f"-h 127.0.0.1 -p {port} -k {sock_dir} -F",
            "start",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return f"postgresql://forkops_test_owner@127.0.0.1:{port}/postgres", data_dir


@pytest.fixture(scope="session")
def pg_database_url():
    """Return a disposable vanilla PostgreSQL 16+ URL with `0001_core_v1.sql` applied."""
    env_url = os.environ.get("TEST_DATABASE_URL")
    if env_url:
        dbname = str(conninfo_to_dict(env_url).get("dbname") or "")
        if not dbname.startswith("forkops_test"):
            pytest.fail(f"TEST_DATABASE_URL must target a disposable forkops_test* database, got {dbname!r}")
        with psycopg.connect(env_url, autocommit=True) as conn:
            apply_core_schema(conn)
        yield env_url
        return

    tmp_dir = Path(tempfile.mkdtemp(prefix="forkops_core_pg_"))
    url, data_dir = _start_ephemeral_postgres(tmp_dir)
    try:
        with psycopg.connect(url, autocommit=True) as conn:
            apply_core_schema(conn)
        yield url
    finally:
        pg_ctl = shutil.which("pg_ctl")
        if pg_ctl and data_dir.exists():
            subprocess.run(
                [pg_ctl, "-D", str(data_dir), "-m", "immediate", "stop"],
                check=False,
                capture_output=True,
            )
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture
def pg_conn(pg_database_url: str):
    """Per-test rolled-back Postgres connection so every test starts clean."""
    with psycopg.connect(pg_database_url, autocommit=True, row_factory=dict_row) as conn:
        with conn.transaction(force_rollback=True):
            yield conn
