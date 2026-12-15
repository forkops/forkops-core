"""Unified Versioned Dimensional Goals service and providers (zero Google Sheets OAuth)."""

from .drawer import build_goals_drawer
from .file_provider import FileGoalsProvider, parse_goals_csv, parse_goals_yaml
from .runtime_provider import HubSpotNativeGoalsProvider, RuntimeGoalsProvider
from .service import (
    MAX_DECIMALS_ERROR,
    POSITIVE_AMOUNT_ERROR,
    GoalValidationError,
    capture_snapshot_goals,
    compute_goal_changes,
    get_metric_spec,
    list_goal_versions,
    normalize_goal_amount,
    normalize_goal_row,
    record_goal_version,
    resolve_effective_goals,
    resolve_goal_metric,
    restore_goal_version,
    save_goals_slice,
)

__all__ = [
    "MAX_DECIMALS_ERROR",
    "POSITIVE_AMOUNT_ERROR",
    "FileGoalsProvider",
    "GoalValidationError",
    "HubSpotNativeGoalsProvider",
    "RuntimeGoalsProvider",
    "build_goals_drawer",
    "capture_snapshot_goals",
    "compute_goal_changes",
    "get_metric_spec",
    "list_goal_versions",
    "normalize_goal_amount",
    "normalize_goal_row",
    "parse_goals_csv",
    "parse_goals_yaml",
    "record_goal_version",
    "resolve_effective_goals",
    "resolve_goal_metric",
    "restore_goal_version",
    "save_goals_slice",
]
