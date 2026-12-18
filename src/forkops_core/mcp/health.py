"""Health (`/healthz`) and readiness (`/readyz`) checks for ForkOps Core HTTP servers."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from starlette.responses import JSONResponse

from forkops_core import ABI_VERSION, __version__

LOG = logging.getLogger(__name__)


class HealthProbe:
    """Checks liveness and optional PostgreSQL connectivity for HTTP MCP deployments."""

    def __init__(
        self,
        *,
        db_check: Callable[[], bool] | None = None,
        demo: bool = False,
    ) -> None:
        self._db_check = db_check
        self._demo = demo

    def healthz(self) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "forkops-core-mcp",
                "version": __version__,
                "abi_version": ABI_VERSION,
                "mode": "demo" if self._demo else "standard",
            },
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )

    def readyz(self) -> JSONResponse:
        if self._demo or self._db_check is None:
            return JSONResponse(
                {
                    "status": "ready",
                    "database": "in_memory_demo" if self._demo else "unconfigured",
                    "abi_version": ABI_VERSION,
                },
                status_code=200,
                headers={"Cache-Control": "no-store"},
            )
        try:
            ok = bool(self._db_check())
        except Exception as exc:
            LOG.warning("readyz database probe failed (%s)", type(exc).__name__)
            return JSONResponse(
                {"status": "not_ready", "database": "unavailable"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        if not ok:
            return JSONResponse(
                {"status": "not_ready", "database": "unavailable"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(
            {"status": "ready", "database": "ok", "abi_version": ABI_VERSION},
            status_code=200,
            headers={"Cache-Control": "no-store"},
        )


def make_pool_db_check(pool: Any) -> Callable[[], bool]:
    """Return a fast `SELECT 1` readiness check bound to a `ConnectionPool`."""

    def _check() -> bool:
        with pool.transaction(read_only=True) as conn:
            row = conn.execute("SELECT 1 AS ok").fetchone()
            return bool(row and row.get("ok") == 1)

    return _check
