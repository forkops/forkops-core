"""Bounded, thread-safe PostgreSQL connection pool for ForkOps Core."""

from __future__ import annotations

import os
import queue
import threading
import time
import weakref
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from forkops_core.observability.db_tls import connect_postgres


def configured_pool_max_size(
    default: int = 16,
    *,
    minimum: int = 2,
    maximum: int = 40,
    env: Mapping[str, str] | None = None,
) -> int:
    """Parse FORKOPS_DB_POOL_MAX_SIZE safely with strict lower/upper bounds."""
    environ = os.environ if env is None else env
    raw = environ.get("FORKOPS_DB_POOL_MAX_SIZE")
    if raw is None:
        return max(minimum, min(default, maximum))
    try:
        parsed = int(raw.strip())
    except ValueError:
        return max(minimum, min(default, maximum))
    return max(minimum, min(parsed, maximum))


DEFAULT_STATEMENT_TIMEOUT_MS = 30_000
DEFAULT_IDLE_IN_TX_TIMEOUT_MS = 60_000


def _configured_timeout_ms(
    env_key: str,
    default_ms: int,
    *,
    minimum: int = 1_000,
    maximum: int = 300_000,
    env: Mapping[str, str] | None = None,
) -> int:
    environ = os.environ if env is None else env
    raw = environ.get(env_key)
    if raw is None:
        return default_ms
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default_ms
    if parsed == 0:
        return 0
    return max(minimum, min(parsed, maximum))


class ConnectionPool:
    """Simple bounded LIFO/FIFO psycopg connection pool with idle TTL and health checks."""

    def __init__(
        self,
        database_url: str,
        *,
        max_size: int | None = None,
        max_idle_seconds: float = 60.0,
        acquire_timeout: float = 10.0,
        connect_timeout: int = 15,
        statement_timeout_ms: int | None = None,
        idle_in_transaction_session_timeout_ms: int | None = None,
    ) -> None:
        self.database_url = database_url
        self.max_size = max_size if max_size is not None else configured_pool_max_size()
        self.max_idle_seconds = float(max_idle_seconds)
        self.acquire_timeout = float(acquire_timeout)
        self.connect_timeout = int(connect_timeout)
        self.statement_timeout_ms = (
            max(0, int(statement_timeout_ms))
            if statement_timeout_ms is not None
            else _configured_timeout_ms("FORKOPS_DB_STATEMENT_TIMEOUT_MS", DEFAULT_STATEMENT_TIMEOUT_MS)
        )
        self.idle_in_transaction_session_timeout_ms = (
            max(0, int(idle_in_transaction_session_timeout_ms))
            if idle_in_transaction_session_timeout_ms is not None
            else _configured_timeout_ms("FORKOPS_DB_IDLE_IN_TX_TIMEOUT_MS", DEFAULT_IDLE_IN_TX_TIMEOUT_MS)
        )
        self._slots = threading.BoundedSemaphore(self.max_size)
        self._idle: queue.Queue[tuple[psycopg.Connection[Any], float]] = queue.Queue(maxsize=self.max_size)
        self._closed = False
        self._lock = threading.Lock()
        weakref.finalize(self, self.close)

    @staticmethod
    def _close_quietly(conn: psycopg.Connection[Any] | None) -> None:
        if conn is None:
            return
        try:
            if not conn.closed:
                conn.close()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
        while True:
            try:
                conn, _ = self._idle.get_nowait()
            except queue.Empty:
                break
            self._close_quietly(conn)

    def _acquire(self) -> psycopg.Connection[Any]:
        if self._closed:
            raise RuntimeError("ConnectionPool is closed")
        if not self._slots.acquire(timeout=self.acquire_timeout):
            raise TimeoutError("Timed out waiting for a PostgreSQL connection from pool")
        try:
            now = time.monotonic()
            while True:
                try:
                    conn, returned_at = self._idle.get_nowait()
                except queue.Empty:
                    break
                if (
                    conn.closed
                    or conn.broken
                    or conn.info.transaction_status != TransactionStatus.IDLE
                    or (now - returned_at) > self.max_idle_seconds
                ):
                    self._close_quietly(conn)
                    continue
                return conn

            return connect_postgres(
                self.database_url,
                autocommit=True,
                row_factory=dict_row,
                connect_timeout=self.connect_timeout,
                prepare_threshold=None,
            )
        except BaseException:
            self._slots.release()
            raise

    def _release(self, conn: psycopg.Connection[Any] | None, *, discard: bool = False) -> None:
        try:
            if (
                discard
                or self._closed
                or conn is None
                or conn.closed
                or conn.broken
                or conn.info.transaction_status != TransactionStatus.IDLE
            ):
                self._close_quietly(conn)
                return
            try:
                self._idle.put_nowait((conn, time.monotonic()))
            except queue.Full:
                self._close_quietly(conn)
        finally:
            self._slots.release()

    @contextmanager
    def transaction(
        self,
        *,
        read_only: bool = True,
        isolation: str = "REPEATABLE READ",
        team_id: UUID | None = None,
    ):
        """Yield a connection inside an atomic transaction (read-only by default), pinning tenant RLS GUC when team_id is supplied."""
        conn = self._acquire()
        tx_cm = None
        try:
            tx_cm = conn.transaction()
            tx_cm.__enter__()
            mode = "READ ONLY" if read_only else "READ WRITE"
            conn.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}, {mode}")
            if self.statement_timeout_ms > 0:
                conn.execute(f"SET LOCAL statement_timeout = '{self.statement_timeout_ms}ms'")
            if self.idle_in_transaction_session_timeout_ms > 0:
                conn.execute(
                    f"SET LOCAL idle_in_transaction_session_timeout = '{self.idle_in_transaction_session_timeout_ms}ms'"
                )
            if team_id is not None:
                conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(team_id))))))
        except BaseException:
            if tx_cm is not None:
                try:
                    tx_cm.__exit__(None, None, None)
                except Exception:
                    pass
            self._release(conn, discard=True)
            raise

        exc_info: tuple[Any, Any, Any] = (None, None, None)
        try:
            yield conn
        except BaseException as exc:
            exc_info = (type(exc), exc, exc.__traceback__)
            raise
        finally:
            try:
                tx_cm.__exit__(*exc_info)
            finally:
                self._release(conn, discard=(exc_info[0] is not None))
