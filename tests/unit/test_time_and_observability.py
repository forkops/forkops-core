"""Unit tests for core time/fiscal calendar, path resolution, and observability."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from forkops_core import ABI_VERSION, __version__
from forkops_core.observability import (
    connect_postgres,
    event,
    feedback_enabled,
    resolve_postgres_tls,
    sanitize_hubspot_endpoint,
)
from forkops_core.paths import core_schema_path, sql_dir
from forkops_core.time import (
    DEFAULT_TIMEZONE,
    canonicalize_timezone,
    day_bounds,
    fiscal_month_for_date,
    fiscal_quarter_for_date,
    local_date,
    period_bounds,
)


def test_version_and_paths():
    assert ABI_VERSION == "1.0"
    assert __version__.startswith("1.")
    assert sql_dir().is_dir()
    assert core_schema_path().is_file()


def test_timezone_canonicalization_and_dst_day_bounds():
    assert canonicalize_timezone("US/Central") == "America/Chicago"
    assert canonicalize_timezone("US/Eastern") == "America/New_York"
    assert canonicalize_timezone("GB") == "Europe/London"
    assert canonicalize_timezone("Invalid/Zone") == DEFAULT_TIMEZONE
    assert canonicalize_timezone(None) == DEFAULT_TIMEZONE

    # DST spring-forward in America/Chicago (2026-03-08 is a 23-hour day)
    start, end = day_bounds(date(2026, 3, 8), timezone_name="America/Chicago")
    assert (end.astimezone(UTC) - start.astimezone(UTC)).total_seconds() == 23 * 3600

    # Midnight UTC conversion into America/New_York
    ts = datetime(2026, 2, 1, 3, 30, tzinfo=UTC)
    assert local_date(ts, timezone_name="America/New_York") == date(2026, 1, 31)
    assert local_date(ts, timezone_name="UTC") == date(2026, 2, 1)

    with pytest.raises(ValueError, match="timezone"):
        local_date(datetime(2026, 11, 18, 12, 0))


def test_dynamic_fiscal_calendar():
    # fy_start_month=2 (default FairHarbor / Section 9)
    assert fiscal_quarter_for_date(date(2026, 11, 18), fy_start_month=2) == "FY27 Q4"
    assert fiscal_month_for_date(date(2026, 11, 18), fy_start_month=2) == "FY27 Nov"
    assert period_bounds("FY27 Q4", fy_start_month=2) == (date(2026, 11, 1), date(2027, 1, 31))
    assert period_bounds("FY27 Q3", fy_start_month=2) == (date(2026, 8, 1), date(2026, 10, 31))
    assert period_bounds("FY27 Nov", fy_start_month=2) == (date(2026, 11, 1), date(2026, 11, 30))

    # Standard calendar year (fy_start_month=1)
    assert fiscal_quarter_for_date(date(2026, 11, 18), fy_start_month=1) == "FY26 Q4"
    assert period_bounds("FY26 Q1", fy_start_month=1) == (date(2026, 1, 1), date(2026, 3, 31))

    # Non-naive ZoneInfo sanity
    assert ZoneInfo("America/Chicago").key == "America/Chicago"


def test_db_tls_and_logging_sanitization():
    clean, tls = resolve_postgres_tls("postgresql://user@127.0.0.1:5432/forkops_test")
    assert tls == {}
    assert "127.0.0.1" in clean

    clean_remote, tls_remote = resolve_postgres_tls("postgresql://user@db.example.com:5432/forkops", env={})
    assert tls_remote["sslmode"] == "verify-full"
    assert tls_remote["sslrootcert"] == "system"
    assert "sslmode" not in clean_remote
    assert callable(connect_postgres)

    assert sanitize_hubspot_endpoint("/crm/objects/2026-09/deals/search?secret=1") == "/crm/objects/2026-09/deals/search"
    assert sanitize_hubspot_endpoint("/crm/pipelines/2026-09/deals/12345/stages") == "/crm/pipelines/2026-09/deals/:id/stages"
    assert sanitize_hubspot_endpoint("/crm/objects/2026-09/contacts") is None

    emitted = event(logging.getLogger("forkops_core.test"), "sync_done", status="ok", raw_secret="leaked")
    assert emitted["event"] == "sync_done"
    assert "raw_secret" not in emitted
    assert feedback_enabled({}) is False
