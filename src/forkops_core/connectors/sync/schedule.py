"""Single-workspace polling runner (`forkops-worker` CLI entrypoint) with backoff & health probes."""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import UUID

import httpx
import psycopg
from psycopg.rows import dict_row

from forkops_core import ABI_VERSION, __version__
from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID
from forkops_core.connectors.hubspot import HubSpotConnector, HubSpotPrivateAppAuth
from forkops_core.connectors.sync.engine import SyncEngine
from forkops_core.db.migrate import apply_core_schema
from forkops_core.db.store import Store
from forkops_core.notifications.cadence import (
    FORECAST_CADENCE_INTERVAL,
    run_forecast_cadence_pass,
)
from forkops_core.observability import configure_logging, connect_postgres, event

_LOGGER = logging.getLogger("forkops_core.connectors.sync.schedule")
DEFAULT_BACKOFF_BASE_SECONDS = 10.0
DEFAULT_BACKOFF_MAX_SECONDS = 300.0
DEFAULT_MAX_CONSECUTIVE_FAILURES_FOR_READY = 5


class WorkerHealthState:
    """Thread-safe health & readiness state for the background sync worker."""

    def __init__(self, *, max_consecutive_failures_for_ready: int = DEFAULT_MAX_CONSECUTIVE_FAILURES_FOR_READY) -> None:
        self._lock = threading.Lock()
        self._started_at = datetime.now(UTC).isoformat()
        self._last_success_at: str | None = None
        self._last_failure_at: str | None = None
        self._last_error_type: str | None = None
        self._consecutive_failures = 0
        self._cycles_completed = 0
        self._max_consecutive_failures = max(1, int(max_consecutive_failures_for_ready))

    def record_success(self) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock:
            self._consecutive_failures = 0
            self._cycles_completed += 1
            self._last_success_at = now
            self._last_error_type = None

    def record_failure(self, *, error_type: str, consecutive_failures: int) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock:
            self._consecutive_failures = consecutive_failures
            self._last_failure_at = now
            self._last_error_type = error_type[:64]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "started_at": self._started_at,
                "last_success_at": self._last_success_at,
                "last_failure_at": self._last_failure_at,
                "last_error_type": self._last_error_type,
                "consecutive_failures": self._consecutive_failures,
                "cycles_completed": self._cycles_completed,
                "max_consecutive_failures": self._max_consecutive_failures,
            }


class WorkerHealthServer:
    """Lightweight daemon HTTP server exposing `/healthz` and `/readyz` for ECS/EKS probes."""

    def __init__(self, server: ThreadingHTTPServer, thread: threading.Thread) -> None:
        self._server = server
        self._thread = thread

    @property
    def host(self) -> str:
        return str(self._server.server_address[0])

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def start_worker_health_server(
    *,
    port: int,
    state: WorkerHealthState,
    host: str = "0.0.0.0",
    db_check: Callable[[], bool] | None = None,
) -> WorkerHealthServer:
    """Start a background `/healthz` + `/readyz` HTTP probe thread for `forkops-worker`."""

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never emit raw HTTP access logs.
            return

        def _write_json(self, status_code: int, payload: dict[str, Any], *, head_only: bool = False) -> None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _dispatch(self, *, head_only: bool = False) -> None:
            path = self.path.split("?", 1)[0]
            snap = state.snapshot()
            if path == "/healthz":
                self._write_json(
                    200,
                    {
                        "status": "ok",
                        "service": "forkops-core-worker",
                        "version": __version__,
                        "abi_version": ABI_VERSION,
                        "consecutive_failures": snap["consecutive_failures"],
                        "cycles_completed": snap["cycles_completed"],
                        "last_success_at": snap["last_success_at"],
                    },
                    head_only=head_only,
                )
                return

            if path == "/readyz":
                if snap["consecutive_failures"] >= snap["max_consecutive_failures"]:
                    self._write_json(
                        503,
                        {
                            "status": "not_ready",
                            "service": "forkops-core-worker",
                            "reason": "consecutive_sync_failures",
                            "consecutive_failures": snap["consecutive_failures"],
                            "last_error_type": snap["last_error_type"],
                        },
                        head_only=head_only,
                    )
                    return

                if db_check is not None:
                    try:
                        db_ok = bool(db_check())
                    except Exception:
                        db_ok = False
                    if not db_ok:
                        self._write_json(
                            503,
                            {
                                "status": "not_ready",
                                "service": "forkops-core-worker",
                                "database": "unavailable",
                            },
                            head_only=head_only,
                        )
                        return

                self._write_json(
                    200,
                    {
                        "status": "ready",
                        "service": "forkops-core-worker",
                        "abi_version": ABI_VERSION,
                        "consecutive_failures": snap["consecutive_failures"],
                        "last_success_at": snap["last_success_at"],
                    },
                    head_only=head_only,
                )
                return

            self._write_json(404, {"error": "not_found"}, head_only=head_only)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch(head_only=False)

        def do_HEAD(self) -> None:  # noqa: N802
            self._dispatch(head_only=True)

    server = ThreadingHTTPServer((host, port), _Handler)
    thread = threading.Thread(target=server.serve_forever, name="forkops-worker-health", daemon=True)
    thread.start()
    return WorkerHealthServer(server, thread)


def _make_worker_db_check(database_url: str, *, ttl_seconds: float = 5.0) -> Callable[[], bool]:
    lock = threading.Lock()
    cached: dict[str, Any] = {"checked_at": 0.0, "ok": False}

    def _check() -> bool:
        now = time.monotonic()
        with lock:
            if cached["checked_at"] > 0.0 and (now - cached["checked_at"]) < ttl_seconds:
                return bool(cached["ok"])
        ok = False
        try:
            with connect_postgres(database_url, autocommit=True, row_factory=dict_row, connect_timeout=5) as conn:
                row = conn.execute("SELECT 1 AS ok").fetchone()
                ok = bool(row and row.get("ok") == 1)
        except Exception:
            ok = False
        with lock:
            cached["checked_at"] = time.monotonic()
            cached["ok"] = ok
        return ok

    return _check


def _compute_backoff_seconds(
    consecutive_failures: int,
    *,
    base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
) -> float:
    if consecutive_failures <= 0:
        return 0.0
    exp = min(consecutive_failures - 1, 10)
    return float(min(max_seconds, base_seconds * (2**exp)))


def _classify_worker_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPError):
        return "http_error"
    if isinstance(exc, psycopg.Error):
        return "database_error"
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return "network_error"
    if isinstance(exc, (ValueError, KeyError, PermissionError)):
        return "configuration_error"
    return "sync_error"


def _parse_health_port(raw: str | int | None) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    port = int(text)
    if port < 1 or port > 65535:
        raise ValueError("FORKOPS_WORKER_HEALTH_PORT must be between 1 and 65535")
    return port


def _cadence_enabled(env: dict[str, str] | None = None) -> bool:
    environ = os.environ if env is None else env
    raw = str(environ.get("FORKOPS_CADENCE_ENABLED") or "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def run_cadence_once(
    *,
    database_url: str,
    team_id: UUID,
    logger: logging.Logger | None = None,
) -> dict[str, int]:
    """Run one RLS-scoped automated forecast cadence pass on a fresh DB connection."""
    log = logger or _LOGGER
    with connect_postgres(database_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as conn:
        res = run_forecast_cadence_pass(conn, team_id=team_id)
    event(
        log,
        "worker_cadence_completed",
        service="forkops-worker",
        team_id=team_id,
        status="ok",
        programs_checked=res.get("programs_checked", 0),
        cycles_opened=res.get("cycles_opened", 0),
        sent=res.get("sent", 0),
    )
    return res


def run_once(
    *,
    database_url: str,
    team_id: UUID,
    reconcile: bool = False,
    apply_migrations: bool = False,
    run_cadence: bool | None = None,
) -> None:
    """Execute one sync pass and optional automated forecast cadence pass.

    DDL migrations are NOT run during polling unless explicitly requested (F-07).
    Cadence failures are logged and isolated so they never abort CRM syncing.
    """
    do_cadence = _cadence_enabled() if run_cadence is None else bool(run_cadence)
    auth = HubSpotPrivateAppAuth()
    with HubSpotConnector(team_id, auth) as connector:
        with connect_postgres(database_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as conn:
            if apply_migrations:
                apply_core_schema(conn)
            store = Store(conn, team_id)
            with store.sync_lock():
                SyncEngine(store, connector).run_sync(reconcile=reconcile)
            if do_cadence:
                try:
                    res = run_forecast_cadence_pass(conn, team_id=team_id)
                    event(
                        _LOGGER,
                        "worker_cadence_completed",
                        service="forkops-worker",
                        team_id=team_id,
                        status="ok",
                        programs_checked=res.get("programs_checked", 0),
                        cycles_opened=res.get("cycles_opened", 0),
                        sent=res.get("sent", 0),
                    )
                except Exception as cad_exc:
                    event(
                        _LOGGER,
                        "worker_cadence_failed",
                        service="forkops-worker",
                        team_id=team_id,
                        status="error",
                        error_type=type(cad_exc).__name__,
                        error_category=_classify_worker_error(cad_exc),
                    )


def run_polling_loop(
    *,
    database_url: str,
    team_id: UUID,
    reconcile: bool = False,
    interval_seconds: int = 300,
    sync_fn: Callable[..., None] = run_once,
    cadence_fn: Callable[..., Any] | None = None,
    cadence_interval_seconds: float = FORECAST_CADENCE_INTERVAL.total_seconds(),
    run_cadence: bool | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    backoff_max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
    health_state: WorkerHealthState | None = None,
    max_cycles: int | None = None,
    logger: logging.Logger | None = None,
) -> None:
    """Continuously run sync cycles and throttled forecast cadence passes with bounded backoff."""
    log = logger or _LOGGER
    state = health_state or WorkerHealthState()
    cycle_num = 0
    consecutive_failures = 0
    cadence_on = _cadence_enabled() if run_cadence is None else bool(run_cadence)
    cadence_interval = max(1.0, float(cadence_interval_seconds))
    last_cadence_at: float | None = None

    while max_cycles is None or cycle_num < max_cycles:
        cycle_num += 1
        do_reconcile = reconcile or (cycle_num % 12 == 0)
        started = clock_fn()
        cadence_due = cadence_on and (
            last_cadence_at is None or (started - last_cadence_at) >= cadence_interval
        )
        try:
            if sync_fn is run_once and cadence_fn is None:
                sync_fn(
                    database_url=database_url,
                    team_id=team_id,
                    reconcile=do_reconcile,
                    run_cadence=cadence_due,
                )
                if cadence_due:
                    last_cadence_at = clock_fn()
            else:
                sync_fn(database_url=database_url, team_id=team_id, reconcile=do_reconcile)
                if cadence_due and cadence_fn is not None:
                    try:
                        cadence_fn(database_url=database_url, team_id=team_id)
                    except Exception as cad_exc:
                        event(
                            log,
                            "worker_cadence_failed",
                            service="forkops-worker",
                            team_id=team_id,
                            status="error",
                            error_type=type(cad_exc).__name__,
                            error_category=_classify_worker_error(cad_exc),
                        )
                    last_cadence_at = clock_fn()
            duration_ms = int((clock_fn() - started) * 1000)
            consecutive_failures = 0
            state.record_success()
            event(
                log,
                "worker_sync_completed",
                service="forkops-worker",
                team_id=team_id,
                status="ok",
                duration_ms=duration_ms,
                attempt=cycle_num,
            )
            sleep_seconds = float(max(10, interval_seconds))
        except Exception as exc:
            duration_ms = int((clock_fn() - started) * 1000)
            consecutive_failures += 1
            backoff_seconds = _compute_backoff_seconds(
                consecutive_failures,
                base_seconds=backoff_base_seconds,
                max_seconds=backoff_max_seconds,
            )
            error_type = type(exc).__name__
            state.record_failure(error_type=error_type, consecutive_failures=consecutive_failures)
            event(
                log,
                "worker_sync_failed",
                service="forkops-worker",
                team_id=team_id,
                status="error",
                duration_ms=duration_ms,
                attempt=consecutive_failures,
                error_type=error_type,
                error_category=_classify_worker_error(exc),
                backoff_seconds=backoff_seconds,
            )
            sleep_seconds = backoff_seconds

        sleep_fn(sleep_seconds)


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="forkops-worker", description="ForkOps Core single-workspace sync worker")
    parser.add_argument("--once", action="store_true", help="Run a single sync pass and exit")
    parser.add_argument("--reconcile", action="store_true", help="Run deletion reconciliation during sync")
    parser.add_argument("--interval-seconds", type=int, default=300, help="Seconds between polling cycles")
    parser.add_argument(
        "--health-port",
        default=os.environ.get("FORKOPS_WORKER_HEALTH_PORT"),
        help="Optional HTTP port for /healthz and /readyz probes (env: FORKOPS_WORKER_HEALTH_PORT).",
    )
    parser.add_argument(
        "--health-host",
        default=os.environ.get("FORKOPS_WORKER_HEALTH_HOST") or "0.0.0.0",
        help="Bind host for optional worker health HTTP server (default: 0.0.0.0).",
    )
    parser.add_argument(
        "--migrate-on-startup",
        action="store_true",
        default=str(os.environ.get("FORKOPS_WORKER_AUTO_MIGRATE") or "").strip().lower() in {"1", "true", "yes", "on"},
        help="Run schema migrations once at startup (env: FORKOPS_WORKER_AUTO_MIGRATE; default: false).",
    )
    args = parser.parse_args(argv)

    configure_logging()
    database_url = os.environ["DATABASE_URL"]
    raw_tid = (os.environ.get("FORKOPS_TEAM_ID") or "").strip()
    team_id = UUID(raw_tid) if raw_tid else DEFAULT_LOCAL_TEAM_ID

    if args.migrate_on_startup:
        with connect_postgres(database_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as mconn:
            apply_core_schema(mconn)

    if args.once:
        run_once(database_url=database_url, team_id=team_id, reconcile=args.reconcile, apply_migrations=False)
        return 0

    health_port = _parse_health_port(args.health_port)
    health_state = WorkerHealthState()
    health_server: WorkerHealthServer | None = None
    if health_port is not None:
        health_server = start_worker_health_server(
            port=health_port,
            state=health_state,
            host=args.health_host,
            db_check=_make_worker_db_check(database_url),
        )
        event(
            _LOGGER,
            "worker_health_started",
            service="forkops-worker",
            team_id=team_id,
            status="ok",
        )

    try:
        run_polling_loop(
            database_url=database_url,
            team_id=team_id,
            reconcile=args.reconcile,
            interval_seconds=args.interval_seconds,
            health_state=health_state,
        )
    finally:
        if health_server is not None:
            health_server.close()
    return 0
