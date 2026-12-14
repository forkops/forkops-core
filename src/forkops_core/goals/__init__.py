"""Unified Versioned Dimensional Goals service and providers (zero Google Sheets OAuth)."""

from .file_provider import FileGoalsProvider, parse_goals_csv, parse_goals_yaml
from .runtime_provider import HubSpotNativeGoalsProvider, RuntimeGoalsProvider
from .service import (
    GoalValidationError,
    capture_snapshot_goals,
    compute_goal_changes,
    normalize_goal_amount,
    normalize_goal_row,
    record_goal_version,
)

__all__ = [
    "FileGoalsProvider",
    "GoalValidationError",
    "HubSpotNativeGoalsProvider",
    "RuntimeGoalsProvider",
    "capture_snapshot_goals",
    "compute_goal_changes",
    "normalize_goal_amount",
    "normalize_goal_row",
    "parse_goals_csv",
    "parse_goals_yaml",
    "record_goal_version",
]
