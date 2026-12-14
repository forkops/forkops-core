"""Fiscal calendar helpers for Revenue Pulse (delegating to forkops_core.time)."""

from __future__ import annotations

import calendar

from forkops_core.time import (
    DEFAULT_FY_START_MONTH,
    comparison_period,
    fiscal_year,
    horizon_date_for_quarter,
    horizon_offset,
    next_quarter,
    period_bounds,
    period_label,
    shift_period,
    trailing_completed_quarters,
    validate_fy_start_month,
)

MONTHS = tuple(calendar.month_abbr)[1:]

__all__ = [
    "DEFAULT_FY_START_MONTH",
    "MONTHS",
    "comparison_period",
    "fiscal_year",
    "horizon_date_for_quarter",
    "horizon_offset",
    "next_quarter",
    "period_bounds",
    "period_label",
    "shift_period",
    "trailing_completed_quarters",
    "validate_fy_start_month",
]
