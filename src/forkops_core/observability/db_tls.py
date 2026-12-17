"""Vanilla PostgreSQL TLS helper for psycopg connections.

Enforces TLS verification (`sslmode=verify-full` / `verify-ca`) for non-local hosts
unless explicitly overridden in development, using system CA certificates or an
optional user-configured `FORKOPS_PG_SSLROOTCERT` path (zero provider-specific CA files).
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", ""})
_VALID_SSLMODES = frozenset({
    "disable", "allow", "prefer", "require", "verify-ca", "verify-full"
})


def _is_local_host(host: str | None) -> bool:
    raw = str(host or "").strip().lower()
    if raw in _LOCAL_HOSTS or raw.startswith("/"):
        return True
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def resolve_postgres_tls(
    conninfo: str,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Return `(clean_conninfo, tls_kwargs)` safe for vanilla local or remote Postgres 16+."""
    environ = os.environ if env is None else env
    params = conninfo_to_dict(conninfo)
    host = str(params.get("host") or "")
    tls_kwargs: dict[str, Any] = {}

    if _is_local_host(host):
        return conninfo, tls_kwargs

    root_cert = str(params.get("sslrootcert") or environ.get("FORKOPS_PG_SSLROOTCERT") or "").strip()
    if root_cert:
        if root_cert.lower() == "system":
            tls_kwargs["sslrootcert"] = "system"
        else:
            cert_path = Path(root_cert)
            if not cert_path.is_file():
                raise FileNotFoundError(f"Configured FORKOPS_PG_SSLROOTCERT does not exist: {cert_path}")
            tls_kwargs["sslrootcert"] = str(cert_path)

    explicit_mode = str(params.get("sslmode") or environ.get("FORKOPS_PG_SSLMODE") or "").strip().lower()
    if explicit_mode:
        if explicit_mode not in _VALID_SSLMODES:
            raise ValueError(f"Invalid Postgres sslmode: {explicit_mode!r}")
        tls_kwargs["sslmode"] = explicit_mode
    elif root_cert:
        tls_kwargs["sslmode"] = "verify-full"
    else:
        tls_kwargs["sslmode"] = "require"

    for key in ("sslmode", "sslrootcert"):
        params.pop(key, None)

    return make_conninfo(**params), tls_kwargs


_TCP_KEEPALIVE_DEFAULTS: dict[str, int] = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


def connect_postgres(conninfo: str, **kwargs: Any) -> psycopg.Connection[Any]:
    """Open a psycopg connection with safe vanilla Postgres TLS and TCP keepalive defaults."""
    clean_conninfo, tls_kwargs = resolve_postgres_tls(conninfo)
    params = conninfo_to_dict(clean_conninfo)
    host = str(params.get("host") or "").strip()
    keepalive_kwargs: dict[str, Any] = {}
    if not host.startswith("/"):
        for k, v in _TCP_KEEPALIVE_DEFAULTS.items():
            if k not in params and k not in kwargs:
                keepalive_kwargs[k] = v
    merged: dict[str, Any] = {**keepalive_kwargs, **tls_kwargs, **kwargs}
    return psycopg.connect(clean_conninfo, **merged)
