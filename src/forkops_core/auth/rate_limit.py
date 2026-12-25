"""Proxy-aware client IP extraction & bounded sliding-window rate limiting."""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

DEFAULT_RATE_LIMIT_MAX_TRACKED_KEYS = 4096


def parse_trusted_proxy_hops(
    raw: int | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Parse configured trusted reverse-proxy hop count (0 = never trust X-Forwarded-For)."""
    val = raw
    if val is None:
        environ = os.environ if env is None else env
        val = environ.get("FORKOPS_TRUSTED_PROXY_HOPS")
    if val is None:
        return 0
    if isinstance(val, bool):
        raise ValueError("FORKOPS_TRUSTED_PROXY_HOPS must be a non-negative integer")
    if isinstance(val, int):
        hops = val
    else:
        cleaned = str(val).strip()
        if not cleaned:
            return 0
        try:
            hops = int(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid FORKOPS_TRUSTED_PROXY_HOPS value: {val!r}") from exc
    if hops < 0 or hops > 16:
        raise ValueError("FORKOPS_TRUSTED_PROXY_HOPS must be between 0 and 16")
    return hops


def parse_trusted_proxy_cidrs(
    raw: str | Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[IPNetwork, ...]:
    """Parse optional CSV / sequence of trusted reverse-proxy CIDRs or IPs."""
    val = raw
    if val is None:
        environ = os.environ if env is None else env
        val = environ.get("FORKOPS_TRUSTED_PROXY_CIDRS")
    if not val:
        return ()
    items = val.split(",") if isinstance(val, str) else list(val)
    networks: list[IPNetwork] = []
    for item in items:
        cleaned = str(item).strip()
        if not cleaned:
            continue
        try:
            net = ipaddress.ip_network(cleaned, strict=False)
        except ValueError as exc:
            raise ValueError(f"Invalid CIDR/IP in FORKOPS_TRUSTED_PROXY_CIDRS: {cleaned!r}") from exc
        if net not in networks:
            networks.append(net)
    return tuple(networks)


def _normalize_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Strip optional IPv6 brackets or host:port on IPv4
    if cleaned.startswith("["):
        end = cleaned.find("]")
        if end != -1:
            cleaned = cleaned[1:end]
    elif cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return None


def _is_trusted_proxy(ip_str: str | None, trusted_networks: Sequence[IPNetwork]) -> bool:
    if not ip_str or not trusted_networks:
        return False
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in trusted_networks)


def _xff_entries_from_scope(scope: Mapping[str, Any]) -> list[str]:
    entries: list[str] = []
    for raw_k, raw_v in scope.get("headers") or ():
        if raw_k.decode("latin1").lower() != "x-forwarded-for":
            continue
        for part in raw_v.decode("latin1").split(","):
            ip = _normalize_ip(part)
            if ip is not None:
                entries.append(ip)
    return entries


def extract_client_ip(
    scope: Mapping[str, Any],
    *,
    trusted_proxy_hops: int = 0,
    trusted_proxy_networks: Sequence[IPNetwork] = (),
) -> str:
    """Extract client IP safely without trusting spoofable leftmost X-Forwarded-For entries.

    - When `trusted_proxy_hops == 0` and `trusted_proxy_networks` is empty (default):
      ignores `X-Forwarded-For` completely and returns the direct peer IP.
    - When `trusted_proxy_networks` is provided: only trusts `X-Forwarded-For` if the direct
      peer IP is inside a configured trusted proxy CIDR.
    - When `trusted_proxy_hops > 0`: selects the hop `trusted_proxy_hops` from the right of
      `X-Forwarded-For` (e.g. hops=1 behind a single AWS ALB selects the rightmost entry
      appended by the ALB, completely ignoring attacker-spoofed leftmost values).
    - When `trusted_proxy_hops == 0` and `trusted_proxy_networks` is set: walks right-to-left
      peeling off trusted proxy IPs until the first untrusted client IP is reached.
    """
    client = scope.get("client")
    raw_peer = str(client[0]).strip() if isinstance(client, (tuple, list)) and client and client[0] else ""
    peer_ip = _normalize_ip(raw_peer) or (raw_peer or "unknown")

    if trusted_proxy_hops <= 0 and not trusted_proxy_networks:
        return peer_ip

    if trusted_proxy_networks and not _is_trusted_proxy(peer_ip, trusted_proxy_networks):
        return peer_ip

    xff = _xff_entries_from_scope(scope)
    if not xff:
        return peer_ip

    if trusted_proxy_hops > 0:
        if len(xff) >= trusted_proxy_hops:
            return xff[-trusted_proxy_hops]
        return xff[0]

    # CIDR-peeling mode (trusted_proxy_networks set, trusted_proxy_hops == 0):
    # walk right-to-left skipping known proxy IPs.
    for candidate in reversed(xff):
        if not _is_trusted_proxy(candidate, trusted_proxy_networks):
            return candidate
    return xff[0]


class SlidingWindowRateLimiter:
    """Thread-safe, memory-bounded sliding-window rate limiter keyed on arbitrary strings."""

    def __init__(
        self,
        *,
        max_events: int,
        window_seconds: float = 60.0,
        max_tracked_keys: int = DEFAULT_RATE_LIMIT_MAX_TRACKED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_events = max(0, int(max_events))
        self._window_seconds = max(1.0, float(window_seconds))
        self._max_tracked_keys = max(64, int(max_tracked_keys))
        self._clock = clock
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    @property
    def max_events(self) -> int:
        return self._max_events

    @property
    def window_seconds(self) -> float:
        return self._window_seconds

    def _prune_key_locked(self, key: str, now: float) -> deque[float] | None:
        dq = self._events.get(key)
        if dq is None:
            return None
        cutoff = now - self._window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            self._events.pop(key, None)
            return None
        return dq

    def retry_after_seconds(self, key: str) -> int | None:
        """Return Retry-After seconds if `key` is currently at or above the limit, else None."""
        if self._max_events <= 0:
            return None
        now = float(self._clock())
        with self._lock:
            dq = self._prune_key_locked(key, now)
            if dq is None or len(dq) < self._max_events:
                return None
            return max(1, int(self._window_seconds - (now - dq[0])) + 1)

    def record(self, key: str) -> None:
        """Record an event against `key`, evicting the oldest tracked key if at capacity."""
        if self._max_events <= 0:
            return
        now = float(self._clock())
        with self._lock:
            dq = self._prune_key_locked(key, now)
            if dq is None:
                if len(self._events) >= self._max_tracked_keys:
                    oldest_key = min(
                        self._events,
                        key=lambda k: self._events[k][-1] if self._events[k] else 0.0,
                    )
                    self._events.pop(oldest_key, None)
                dq = deque()
                self._events[key] = dq
            dq.append(now)

    def check_and_record(self, key: str) -> int | None:
        """Atomically check limit and record one event if allowed; returns Retry-After seconds if blocked."""
        if self._max_events <= 0:
            return None
        now = float(self._clock())
        with self._lock:
            dq = self._prune_key_locked(key, now)
            if dq is not None and len(dq) >= self._max_events:
                return max(1, int(self._window_seconds - (now - dq[0])) + 1)
            if dq is None:
                if len(self._events) >= self._max_tracked_keys:
                    oldest_key = min(
                        self._events,
                        key=lambda k: self._events[k][-1] if self._events[k] else 0.0,
                    )
                    self._events.pop(oldest_key, None)
                dq = deque()
                self._events[key] = dq
            dq.append(now)
            return None
