"""Read-only HubSpot 2026-09 HTTP client with strict method/path firewall, rate limiter, and 429 backoff."""

from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx

from forkops_core.observability.logging import sanitize_hubspot_endpoint
from forkops_core.protocols.connector import AuthAdapter
from forkops_core.time import canonicalize_timezone

API_BASE = "https://api.hubapi.com"
HUBSPOT_API_VERSION = "2026-09"

DEAL_CORE_PROPERTIES = (
    "dealname",
    "amount",
    "closedate",
    "dealstage",
    "pipeline",
    "hubspot_owner_id",
    "dealtype",
    "hs_forecast_category",
    "createdate",
    "hs_lastmodifieddate",
    "deal_currency_code",
    "amount_in_home_currency",
    "forkops_fixture",
    "forkops_seed",
)

COMPANY_B2B_PROPERTIES = (
    "name",
    "domain",
    "industry",
    "numberofemployees",
    "annualrevenue",
    "city",
    "state",
    "country",
    "zip",
    "hs_lastmodifieddate",
)

HISTORY_PROPERTIES = ("dealstage", "amount", "closedate", "hubspot_owner_id", "pipeline")
HISTORY_BATCH_SIZE = 50
MAX_PAGINATION_PAGES = 10_000

GOAL_TARGET_PROPERTIES = (
    "hs_goal_name",
    "hubspot_owner_id",
    "hs_assignee_team_id",
    "hs_pipeline",
    "hs_start_datetime",
    "hs_end_datetime",
    "hs_milestone",
    "hs_target_amount",
    "hs_goal_target_currency_code",
    "hs_kpi_object_type_id",
    "hs_kpi_property_name",
    "hs_kpi_metric_type",
    "hs_lastmodifieddate",
)

# Contacts are strictly excluded from ALL_SYNC_OBJECTS by ForkOps's Zero-PII Law.
REVOPS_OBJECTS = ("companies", "products", "line_items", "quotes", "forecasts")
ALL_SYNC_OBJECTS = ("deals", *REVOPS_OBJECTS)

ALLOWED_ASSOCIATION_PAIRS = frozenset({
    ("deals", "companies"),
    ("deals", "line_items"),
    ("deals", "quotes"),
    ("line_items", "deals"),
    ("line_items", "products"),
    ("quotes", "deals"),
})

ALLOWED_GET_PATHS = frozenset({
    f"/crm/owners/{HUBSPOT_API_VERSION}",
    f"/account-info/{HUBSPOT_API_VERSION}/details",
    f"/crm/pipelines/{HUBSPOT_API_VERSION}/deals",
    f"/crm/objects/{HUBSPOT_API_VERSION}/goal_targets",
    *(f"/crm/objects/{HUBSPOT_API_VERSION}/{obj}" for obj in ALL_SYNC_OBJECTS),
    *(f"/crm/properties/{HUBSPOT_API_VERSION}/{obj}" for obj in ALL_SYNC_OBJECTS),
})

ALLOWED_POST_PATHS = frozenset({
    f"/crm/objects/{HUBSPOT_API_VERSION}/goal_targets/search",
    f"/crm/objects/{HUBSPOT_API_VERSION}/goal_targets/batch/read",
    *(f"/crm/objects/{HUBSPOT_API_VERSION}/{obj}/search" for obj in ALL_SYNC_OBJECTS),
    *(f"/crm/objects/{HUBSPOT_API_VERSION}/{obj}/batch/read" for obj in ALL_SYNC_OBJECTS),
    *(
        f"/crm/associations/{HUBSPOT_API_VERSION}/{src}/{dst}/batch/read"
        for src, dst in ALLOWED_ASSOCIATION_PAIRS
    ),
})

_PIPELINE_GET_RE = re.compile(rf"^/crm/pipelines/{HUBSPOT_API_VERSION}/deals/[A-Za-z0-9_-]{{1,128}}\Z")
_PIPELINE_STAGES_RE = re.compile(rf"^/crm/pipelines/{HUBSPOT_API_VERSION}/deals/[A-Za-z0-9_-]{{1,128}}/stages\Z")
_ASSOC_GET_RE = re.compile(
    rf"^/crm/objects/{HUBSPOT_API_VERSION}/(?:"
    r"deals/[A-Za-z0-9_-]{1,128}/associations/(?:companies|line_items|quotes)"
    r"|line_items/[A-Za-z0-9_-]{1,128}/associations/(?:deals|products)"
    r"|quotes/[A-Za-z0-9_-]{1,128}/associations/deals)\Z"
)
_CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}\Z")


def validate_currency_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    return code if _CURRENCY_CODE_RE.fullmatch(code) else None


def parse_hubspot_timestamp(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    raw = str(value).strip()
    if not raw:
        return None
    if raw.isdigit() or (raw.startswith("-") and raw[1:].isdigit()):
        try:
            ms = int(raw)
            return datetime.fromtimestamp(ms / 1000.0, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _env_max_rps(default: int = 8) -> int:
    raw = os.environ.get("HUBSPOT_MAX_REQUESTS_PER_SECOND")
    if not raw:
        return default
    try:
        return max(1, min(15, int(raw)))
    except ValueError:
        return default


class ReadOnlyViolationError(PermissionError):
    """Raised fail-closed whenever code attempts a non-allowlisted HTTP method or path."""


class HubSpotError(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        status_code: int | None = None,
        reason: str | None = None,
        endpoint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason
        self.endpoint = endpoint


class HubSpotPermissionError(HubSpotError):
    pass


class HubSpotHistoryIncomplete(HubSpotError):
    pass


class HubSpotRateLimited(HubSpotError):
    pass


class AccountRateLimiter:
    """Thread-safe sliding-window rate limiter with adaptive 429 backoff."""

    def __init__(
        self,
        *,
        max_requests: int = _env_max_rps(8),
        max_search_requests: int = 4,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_requests = max(1, int(max_requests))
        self.max_search_requests = max(1, int(max_search_requests))
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._all_hits: deque[float] = deque()
        self._search_hits: deque[float] = deque()
        self._backoff_until = 0.0

    def backoff(self, delay_seconds: float) -> None:
        d = max(0.1, min(30.0, float(delay_seconds)))
        with self._lock:
            self._backoff_until = max(self._backoff_until, self._clock() + d)
        self._sleep(d)

    def acquire(self, *, is_search: bool = False) -> None:
        while True:
            wait = 0.0
            with self._lock:
                now = self._clock()
                if now < self._backoff_until:
                    wait = self._backoff_until - now
                else:
                    cutoff = now - 1.0
                    while self._all_hits and self._all_hits[0] <= cutoff:
                        self._all_hits.popleft()
                    while self._search_hits and self._search_hits[0] <= cutoff:
                        self._search_hits.popleft()

                    if len(self._all_hits) >= self.max_requests:
                        wait = max(wait, (self._all_hits[0] + 1.0) - now)
                    if is_search and len(self._search_hits) >= self.max_search_requests:
                        wait = max(wait, (self._search_hits[0] + 1.0) - now)
                    if wait <= 0.0:
                        self._all_hits.append(now)
                        if is_search:
                            self._search_hits.append(now)
                        return
            self._sleep(max(0.01, wait))


def assert_readonly_hubspot_request(method: str, path: str) -> None:
    """Fail-closed firewall: permits strictly allowlisted read-only GET/search/batch-read paths."""
    verb = str(method or "").strip().upper()
    clean_path = str(path or "").split("?", 1)[0].strip()
    if verb == "GET":
        if (
            clean_path in ALLOWED_GET_PATHS
            or _PIPELINE_GET_RE.fullmatch(clean_path)
            or _PIPELINE_STAGES_RE.fullmatch(clean_path)
            or _ASSOC_GET_RE.fullmatch(clean_path)
        ):
            return
        raise ReadOnlyViolationError(f"Blocked non-allowlisted HubSpot GET path: {clean_path!r}")
    if verb == "POST":
        if clean_path in ALLOWED_POST_PATHS:
            return
        raise ReadOnlyViolationError(f"Blocked non-allowlisted HubSpot POST path (read-only allowlist): {clean_path!r}")
    raise ReadOnlyViolationError(f"Blocked mutating HTTP method {verb!r} on HubSpot read-only client")


class ReadOnlyHubSpot:
    """Strictly read-only HubSpot 2026-09 client with injectable transport and AuthAdapter."""

    def __init__(
        self,
        team_id: UUID,
        auth: AuthAdapter,
        *,
        transport: httpx.BaseTransport | None = None,
        limiter: AccountRateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 20.0,
    ) -> None:
        self.team_id = team_id
        self.auth = auth
        self._transport = transport
        self._sleep = sleep
        self._timeout = float(timeout)
        self._limiter = limiter or AccountRateLimiter(sleep=sleep)
        self._client: httpx.Client | None = None
        self._client_lock = threading.Lock()
        self.request_log: list[tuple[str, str]] = []

    def _http_client(self) -> httpx.Client:
        with self._client_lock:
            if self._client is None or getattr(self._client, "is_closed", False):
                client_kwargs: dict[str, Any] = {"timeout": self._timeout, "follow_redirects": False}
                if self._transport is not None:
                    client_kwargs["transport"] = self._transport
                self._client = httpx.Client(**client_kwargs)
            return self._client

    def close(self) -> None:
        with self._client_lock:
            client = self._client
            self._client = None
        if client is not None and not getattr(client, "is_closed", False):
            client.close()

    def __enter__(self) -> ReadOnlyHubSpot:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        verb = method.strip().upper()
        assert_readonly_hubspot_request(verb, path)
        safe_endpoint = sanitize_hubspot_endpoint(path) or path
        is_search = path.endswith("/search")

        client = self._http_client()
        attempt = 0
        refreshed = False
        while attempt <= 3:
            self._limiter.acquire(is_search=is_search)
            headers = dict(self.auth.authorization_headers(self.team_id))
            headers.setdefault("Accept", "application/json")
            self.request_log.append((verb, path))
            try:
                resp = client.request(verb, f"{API_BASE}{path}", params=params, json=body, headers=headers)
            except httpx.TransportError:
                if attempt == 3:
                    raise HubSpotError(
                        "HubSpot transport failed after retries",
                        reason="hubspot_transport_error",
                        endpoint=safe_endpoint,
                    ) from None
                self._sleep(float(2**attempt))
                attempt += 1
                continue

            if resp.status_code == 401 and not refreshed:
                try:
                    did_refresh = self.auth.refresh_if_needed(self.team_id, force=True)
                except TypeError:
                    did_refresh = self.auth.refresh_if_needed(self.team_id)
                if did_refresh:
                    refreshed = True
                    continue

            if resp.status_code == 429 or resp.status_code >= 500:
                try:
                    delay = float(resp.headers.get("Retry-After", str(2**attempt)))
                except ValueError:
                    delay = float(2**attempt)
                delay = max(0.1, min(delay, 30.0))
                if attempt == 3:
                    if resp.status_code == 429:
                        raise HubSpotRateLimited(
                            "HubSpot HTTP 429 after retries",
                            status_code=429,
                            reason="rate_limit",
                            endpoint=safe_endpoint,
                        )
                    raise HubSpotError(
                        f"HubSpot HTTP {resp.status_code} after retries",
                        status_code=resp.status_code,
                        reason="hubspot_http_error",
                        endpoint=safe_endpoint,
                    )
                if resp.status_code == 429:
                    self._limiter.backoff(delay)
                else:
                    self._sleep(delay)
                attempt += 1
                continue

            if resp.status_code == 403:
                raise HubSpotPermissionError(
                    "HubSpot read permission unavailable",
                    status_code=403,
                    reason="permission_denied",
                    endpoint=safe_endpoint,
                )

            if path == f"/crm/objects/{HUBSPOT_API_VERSION}/deals/batch/read" and resp.status_code in {207, 404}:
                raise HubSpotHistoryIncomplete(
                    "HubSpot returned incomplete property history",
                    status_code=resp.status_code,
                    reason="history_incomplete",
                    endpoint=safe_endpoint,
                )

            allow_207 = path.startswith(f"/crm/associations/{HUBSPOT_API_VERSION}/") and path.endswith("/batch/read")
            if resp.status_code not in ({200, 207} if allow_207 else {200}):
                raise HubSpotError(
                    f"HubSpot HTTP {resp.status_code}",
                    status_code=resp.status_code,
                    reason="hubspot_http_error",
                    endpoint=safe_endpoint,
                )
            try:
                data = resp.json()
            except ValueError:
                raise HubSpotError(
                    "HubSpot returned invalid JSON",
                    reason="invalid_payload",
                    endpoint=safe_endpoint,
                ) from None
            if not isinstance(data, dict):
                raise HubSpotError(
                    "HubSpot returned unexpected JSON root",
                    reason="invalid_payload",
                    endpoint=safe_endpoint,
                )
            return data
        raise HubSpotError("HubSpot request exhausted retries", endpoint=safe_endpoint)

    def account_details(self) -> dict[str, Any]:
        return self.request("GET", f"/account-info/{HUBSPOT_API_VERSION}/details")

    def account_metadata(self) -> tuple[str | None, str | None, str | None]:
        """Return `(portal_id, canonical_timezone, currency_code)`."""
        data = self.account_details()
        pid = str(data["portalId"]) if data.get("portalId") is not None else None
        tz_raw = data.get("timeZone")
        tz = canonicalize_timezone(tz_raw) if isinstance(tz_raw, str) and tz_raw.strip() else None
        currency = validate_currency_code(data.get("companyCurrency"))
        return pid, tz, currency

    def owners(self, *, max_pages: int = MAX_PAGINATION_PAGES) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        after: str | None = None
        seen_cursors: set[str] = set()
        pages = 0
        page_cap = max(1, int(max_pages))
        while True:
            pages += 1
            if pages > page_cap:
                raise HubSpotError(
                    f"HubSpot owners pagination exceeded max_pages ({page_cap})",
                    reason="pagination_limit",
                    endpoint=f"/crm/owners/{HUBSPOT_API_VERSION}",
                )
            params: dict[str, Any] = {"limit": 500}
            if after:
                params["after"] = after
            data = self.request("GET", f"/crm/owners/{HUBSPOT_API_VERSION}", params=params)
            out.extend(data.get("results") or [])
            next_after = ((data.get("paging") or {}).get("next") or {}).get("after")
            if not next_after:
                break
            cursor_str = str(next_after)
            if cursor_str in seen_cursors:
                raise HubSpotError(
                    "HubSpot owners pagination repeated a previous cursor",
                    reason="pagination_cycle",
                    endpoint=f"/crm/owners/{HUBSPOT_API_VERSION}",
                )
            seen_cursors.add(cursor_str)
            after = cursor_str
        return out

    def pipelines(self) -> list[dict[str, Any]]:
        data = self.request("GET", f"/crm/pipelines/{HUBSPOT_API_VERSION}/deals")
        return list(data.get("results") or [])

    def object_properties(self, object_type: str) -> list[dict[str, Any]]:
        if object_type not in ALL_SYNC_OBJECTS:
            raise ReadOnlyViolationError(f"Unsupported object type for schema fetch: {object_type!r}")
        data = self.request("GET", f"/crm/properties/{HUBSPOT_API_VERSION}/{object_type}")
        return list(data.get("results") or [])

    def iter_object_pages(
        self,
        object_type: str,
        *,
        properties: Sequence[str] = (),
        associations: Sequence[str] = (),
        limit: int = 100,
        max_pages: int = MAX_PAGINATION_PAGES,
    ) -> Iterator[tuple[list[dict[str, Any]], bool]]:
        if object_type not in ALL_SYNC_OBJECTS:
            raise ReadOnlyViolationError(f"Unsupported object type: {object_type!r}")
        after: str | None = None
        seen_cursors: set[str] = set()
        pages = 0
        page_cap = max(1, int(max_pages))
        endpoint = f"/crm/objects/{HUBSPOT_API_VERSION}/{object_type}"
        while True:
            pages += 1
            if pages > page_cap:
                raise HubSpotError(
                    f"HubSpot {object_type} pagination exceeded max_pages ({page_cap})",
                    reason="pagination_limit",
                    endpoint=endpoint,
                )
            params: dict[str, Any] = {"limit": min(100, max(1, int(limit)))}
            if properties:
                params["properties"] = ",".join(properties)
            if associations:
                params["associations"] = ",".join(associations)
            if after:
                params["after"] = after
            data = self.request("GET", endpoint, params=params)
            next_after = ((data.get("paging") or {}).get("next") or {}).get("after")
            yield list(data.get("results") or []), bool(next_after)
            if not next_after:
                break
            cursor_str = str(next_after)
            if cursor_str in seen_cursors:
                raise HubSpotError(
                    f"HubSpot {object_type} pagination repeated a previous cursor",
                    reason="pagination_cycle",
                    endpoint=endpoint,
                )
            seen_cursors.add(cursor_str)
            after = cursor_str

    def list_objects(
        self,
        object_type: str,
        *,
        properties: Sequence[str] = (),
        associations: Sequence[str] = (),
        limit: int = 100,
        max_pages: int = MAX_PAGINATION_PAGES,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page_records, _ in self.iter_object_pages(
            object_type,
            properties=properties,
            associations=associations,
            limit=limit,
            max_pages=max_pages,
        ):
            out.extend(page_records)
        return out

    def search_modified_objects(
        self,
        object_type: str,
        *,
        since_ms: int | None,
        properties: Sequence[str] = (),
        after: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        if object_type not in ALL_SYNC_OBJECTS:
            raise ReadOnlyViolationError(f"Unsupported object type for search: {object_type!r}")
        body: dict[str, Any] = {
            "limit": min(100, max(1, int(limit))),
            "properties": list(properties),
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "ASCENDING"}],
        }
        if since_ms is not None:
            body["filterGroups"] = [
                {
                    "filters": [
                        {
                            "propertyName": "hs_lastmodifieddate",
                            "operator": "GTE",
                            "value": str(int(since_ms)),
                        }
                    ]
                }
            ]
        if after:
            body["after"] = after
        return self.request("POST", f"/crm/objects/{HUBSPOT_API_VERSION}/{object_type}/search", body=body)

    def deal_property_history(
        self,
        deal_ids: Sequence[str],
        *,
        properties: Sequence[str] = HISTORY_PROPERTIES,
    ) -> list[dict[str, Any]]:
        ids = [str(x).strip() for x in deal_ids if str(x).strip()]
        if not ids:
            return []
        results: list[dict[str, Any]] = []
        for idx in range(0, len(ids), HISTORY_BATCH_SIZE):
            chunk = ids[idx : idx + HISTORY_BATCH_SIZE]
            data = self.request(
                "POST",
                f"/crm/objects/{HUBSPOT_API_VERSION}/deals/batch/read",
                body={
                    "inputs": [{"id": i} for i in chunk],
                    "properties": ["createdate", *properties],
                    "propertiesWithHistory": list(properties),
                },
            )
            results.extend(data.get("results") or [])
        return results

    def goal_targets(self, *, max_pages: int = MAX_PAGINATION_PAGES) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        after: str | None = None
        seen_cursors: set[str] = set()
        pages = 0
        page_cap = max(1, int(max_pages))
        endpoint = f"/crm/objects/{HUBSPOT_API_VERSION}/goal_targets"
        while True:
            pages += 1
            if pages > page_cap:
                raise HubSpotError(
                    f"HubSpot goal_targets pagination exceeded max_pages ({page_cap})",
                    reason="pagination_limit",
                    endpoint=endpoint,
                )
            params: dict[str, Any] = {
                "limit": 100,
                "properties": ",".join(GOAL_TARGET_PROPERTIES),
            }
            if after:
                params["after"] = after
            data = self.request("GET", endpoint, params=params)
            out.extend(data.get("results") or [])
            next_after = ((data.get("paging") or {}).get("next") or {}).get("after")
            if not next_after:
                break
            cursor_str = str(next_after)
            if cursor_str in seen_cursors:
                raise HubSpotError(
                    "HubSpot goal_targets pagination repeated a previous cursor",
                    reason="pagination_cycle",
                    endpoint=endpoint,
                )
            seen_cursors.add(cursor_str)
            after = cursor_str
        return out
