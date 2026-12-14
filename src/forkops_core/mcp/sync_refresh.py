"""Read-only sync status inspection and pluggable refresh seam for ForkOps Core."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from forkops_core.db.reader import QueryError
from forkops_core.time import canonicalize_timezone, resolve_zone

DEFAULT_STALE_GRACE = timedelta(minutes=15)
_US_TZ_SHORT: dict[str, str] = {
    "EST": "ET",
    "EDT": "ET",
    "CST": "CT",
    "CDT": "CT",
    "MST": "MT",
    "MDT": "MT",
    "PST": "PT",
    "PDT": "PT",
}

RefreshStatus = Literal[
    "completed",
    "in_flight",
    "rate_limited",
    "timed_out",
    "unavailable",
    "idle",
    "syncing",
]


@dataclass(frozen=True)
class RefreshOutcome:
    status: RefreshStatus
    run_id: str | None = None
    retry_after_seconds: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "run_id": self.run_id,
            "retry_after_seconds": self.retry_after_seconds,
        }


def _utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def format_updated_stamp(observed: datetime, tz_name: str | None = None) -> str:
    """Format concise local timestamp with zone abbreviation: e.g. 'Updated 10:04 AM CT'."""
    local_dt = _utc(observed).astimezone(resolve_zone(tz_name))
    hour_12 = local_dt.strftime("%I").lstrip("0") or "12"
    raw_tz = local_dt.tzname() or ""
    abbr = _US_TZ_SHORT.get(raw_tz, raw_tz)
    suffix = f" {abbr}" if abbr else ""
    return f"Updated {hour_12}:{local_dt.strftime('%M %p')}{suffix}"


def format_relative_time(observed: datetime, now: datetime) -> str:
    """Format concise relative time for the Updated tooltip."""
    age_sec = max(0, int((_utc(now) - _utc(observed)).total_seconds()))
    if age_sec < 60:
        return "Just now"
    mins = age_sec // 60
    if mins < 60:
        return f"{mins}m ago"
    hrs = age_sec // 3600
    if hrs < 24:
        return f"{hrs}h ago"
    days = age_sec // 86400
    if days == 1:
        return "Yesterday"
    return f"{days}d ago"


def is_state_stale(
    state: Mapping[str, str],
    observed: datetime | None,
    *,
    is_demo: bool = False,
    now: datetime | None = None,
    grace: timedelta = DEFAULT_STALE_GRACE,
) -> bool:
    """Schedule-aware freshness check; static demo fixtures never flash a yellow Stale badge."""
    if str(state.get("stale") or "").strip().lower() == "true":
        return True
    if is_demo:
        return False
    if observed is None:
        return False
    current = _utc(now) if now is not None else datetime.now(UTC)
    obs_utc = _utc(observed)
    raw_next = state.get("hubspot.next_sync_at")
    if isinstance(raw_next, str) and raw_next.strip():
        try:
            next_sync_at = datetime.fromisoformat(raw_next.strip())
            if next_sync_at.tzinfo is not None:
                return current > _utc(next_sync_at) + grace
        except ValueError:
            pass
    return (current - obs_utc) > timedelta(hours=24)


def format_updated_label(observed: datetime | None, tz_name: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Compute honest local-time label & relative freshness metadata."""
    if observed is None:
        return {
            "updated_label": None,
            "updated_relative": None,
            "stale": False,
        }
    current = _utc(now) if now is not None else datetime.now(UTC)
    obs_utc = _utc(observed)
    local_dt = obs_utc.astimezone(resolve_zone(tz_name))
    age_sec = max(0, int((current - obs_utc).total_seconds()))
    if age_sec < 60:
        rel = "Just now"
    elif age_sec < 3600:
        mins = age_sec // 60
        rel = f"{mins} minute{'s' if mins != 1 else ''} ago"
    elif age_sec < 86400:
        hrs = age_sec // 3600
        rel = f"{hrs} hour{'s' if hrs != 1 else ''} ago"
    else:
        days = age_sec // 86400
        rel = f"{days} day{'s' if days != 1 else ''} ago"
    hour_12 = local_dt.strftime("%I").lstrip("0") or "12"
    label = f"Updated {hour_12}:{local_dt.strftime('%M %p')}"
    return {
        "updated_label": label,
        "updated_relative": rel,
        "stale": age_sec > 86400,
    }


def check_refresh_status(
    reader: Any,
    *,
    run_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only poll of `public.sync_state` for MCP App refresh status."""
    target_run_id: str | None = None
    if isinstance(run_id, str) and run_id.strip():
        try:
            target_run_id = str(UUID(run_id.strip()))
        except ValueError:
            raise QueryError("Invalid run_id") from None

    state: Mapping[str, str] = {}
    if hasattr(reader, "sync_state_map"):
        try:
            raw_state = reader.sync_state_map()
            if isinstance(raw_state, Mapping):
                state = raw_state
        except Exception:
            state = {}

    ws = reader.workspace() if hasattr(reader, "workspace") else {}
    ws_meta = (ws or {}).get("metadata") if isinstance(ws, Mapping) else {}
    is_demo = bool(getattr(getattr(reader, "actor", None), "is_demo", False)) or bool(
        isinstance(ws_meta, Mapping) and ws_meta.get("demo")
    )
    tz_name = canonicalize_timezone((ws or {}).get("timezone") if isinstance(ws, Mapping) else None)

    last_poll_raw = state.get("hubspot.last_poll_at")
    observed: datetime | None = None
    if isinstance(last_poll_raw, str) and last_poll_raw.strip():
        try:
            observed = _utc(datetime.fromisoformat(last_poll_raw.strip()))
        except ValueError:
            observed = None
    disp = format_updated_label(observed, tz_name, now=now)
    stale = is_state_stale(state, observed, is_demo=is_demo, now=now)

    in_flight_flag = str(state.get("hubspot.sync_in_flight") or "").strip().lower() in {"1", "true", "yes"}
    last_completed = state.get("hubspot.last_completed_run_id") or None
    if target_run_id is not None:
        status = "completed" if (last_completed == target_run_id or not in_flight_flag) else "syncing"
    else:
        status = "syncing" if in_flight_flag else "idle"

    observed_iso = observed.isoformat() if observed is not None else None
    return {
        "status": status,
        "run_id": target_run_id or last_completed,
        "last_poll_at": observed_iso,
        "hubspot_last_poll_at": observed_iso,
        "timezone": tz_name,
        "updated_label": disp["updated_label"],
        "updated_relative": None if is_demo else disp["updated_relative"],
        "stale": stale,
    }


def trigger_refresh(
    *,
    team_id: UUID,
    on_refresh: Callable[[UUID], Mapping[str, Any]] | None = None,
    is_demo: bool = False,
) -> dict[str, Any]:
    """Trigger an optional injected refresh handler (e.g. Cloud wake queue or local sync)."""
    if is_demo or on_refresh is None:
        return RefreshOutcome(status="unavailable", run_id=None, retry_after_seconds=0).to_dict()
    try:
        res = on_refresh(team_id)
        if isinstance(res, Mapping):
            return dict(res)
    except Exception:
        return RefreshOutcome(status="unavailable", run_id=None, retry_after_seconds=0).to_dict()
    return RefreshOutcome(status="completed", run_id=None, retry_after_seconds=0).to_dict()
