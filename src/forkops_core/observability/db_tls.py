"""Vanilla PostgreSQL TLS helper for psycopg connections (F-09).

Enforces certificate & hostname verification (`sslmode=verify-full`, using
`sslrootcert=system` or `FORKOPS_PG_SSLROOTCERT`) by default for all non-local
hosts, including `PGHOST`, `hostaddr`/`PGHOSTADDR`, and multi-host DSNs.
Insecure modes (`disable`, `allow`, `prefer`) on remote hosts are rejected
unless `FORKOPS_ALLOW_INSECURE_LOCAL_DB=true` is explicitly set (e.g., for
local Docker Compose bridge networking).
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_VALID_SSLMODES = frozenset({
    "disable", "allow", "prefer", "require", "verify-ca", "verify-full"
})
_INSECURE_REMOTE_SSLMODES = frozenset({"disable", "allow", "prefer"})
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _is_single_local_entry(raw: str) -> bool:
    entry = raw.strip().lower()
    if not entry:
        return True
    if entry in _LOCAL_HOSTS or entry.startswith("/"):
        return True
    try:
        return ipaddress.ip_address(entry).is_loopback
    except ValueError:
        return False


def _split_csv_hosts(raw: str | None) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.split(",")]


def _is_local_connection(params: Mapping[str, Any], environ: Mapping[str, str]) -> bool:
    """Return True only when every resolved host / hostaddr target is loopback or Unix socket."""
    hosts = _split_csv_hosts(params.get("host") or environ.get("PGHOST"))
    hostaddrs = _split_csv_hosts(params.get("hostaddr") or environ.get("PGHOSTADDR"))

    if not hosts and not hostaddrs:
        # Empty host & empty hostaddr -> libpq defaults to local Unix domain socket.
        return True

    # If ANY hostaddr is present, every hostaddr must be loopback.
    if hostaddrs and not all(_is_single_local_entry(addr) for addr in hostaddrs):
        return False

    # If ANY host is present, every host must be loopback or a Unix socket directory.
    if hosts and not all(_is_single_local_entry(h) for h in hosts):
        return False

    return True


def _is_local_host(host: str | None) -> bool:
    """Check whether a single or comma-separated host string resolves strictly to localhost/loopback."""
    entries = _split_csv_hosts(host)
    if not entries:
        return True
    return all(_is_single_local_entry(e) for e in entries)


def resolve_postgres_tls(
    conninfo: str,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Return `(clean_conninfo, tls_kwargs)` safe for vanilla local or remote Postgres 16+."""
    environ = os.environ if env is None else env
    params = conninfo_to_dict(conninfo)
    tls_kwargs: dict[str, Any] = {}

    if _is_local_connection(params, environ):
        return conninfo, tls_kwargs

    allow_insecure = str(environ.get("FORKOPS_ALLOW_INSECURE_LOCAL_DB") or "").strip().lower() in _TRUTHY

    explicit_mode = str(
        params.get("sslmode")
        or environ.get("FORKOPS_PG_SSLMODE")
        or environ.get("PGSSLMODE")
        or ""
    ).strip().lower()
    if explicit_mode:
        if explicit_mode not in _VALID_SSLMODES:
            raise ValueError(f"Invalid Postgres sslmode: {explicit_mode!r}")
        if explicit_mode in _INSECURE_REMOTE_SSLMODES and not allow_insecure:
            raise ValueError(
                f"Insecure Postgres sslmode={explicit_mode!r} is rejected for non-local hosts; "
                "use sslmode=verify-full (or set FORKOPS_ALLOW_INSECURE_LOCAL_DB=true for local bridge networks)."
            )
        tls_kwargs["sslmode"] = explicit_mode
    else:
        tls_kwargs["sslmode"] = "verify-full"

    root_cert = str(
        params.get("sslrootcert")
        or environ.get("FORKOPS_PG_SSLROOTCERT")
        or environ.get("PGSSLROOTCERT")
        or ""
    ).strip()
    if root_cert:
        if root_cert.lower() == "system":
            tls_kwargs["sslrootcert"] = "system"
        else:
            cert_path = Path(root_cert)
            if not cert_path.is_file():
                raise FileNotFoundError(f"Configured FORKOPS_PG_SSLROOTCERT does not exist: {cert_path}")
            tls_kwargs["sslrootcert"] = str(cert_path)
    elif tls_kwargs["sslmode"] in {"verify-ca", "verify-full"}:
        # Default to system CA trust store so verify-full works out-of-the-box without a custom PEM file.
        tls_kwargs["sslrootcert"] = "system"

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
