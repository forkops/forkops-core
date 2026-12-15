"""Unified Versioned Dimensional Goals provider protocol (zero Google Sheets OAuth)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

GoalSourceTag = Literal["runtime", "file", "hubspot", "document", "demo"]
GoalDimensionType = Literal["team", "rep", "segment", "geo", "industry", "deal_type", "custom"]
GoalMetricUnit = Literal["$", "%", "#"]
ClearMode = Literal["auto", "revert_to_hubspot", "tombstone"]

VALID_GOAL_SOURCES: frozenset[str] = frozenset({"runtime", "file", "hubspot", "document", "demo"})
VALID_GOAL_DIMENSIONS: frozenset[str] = frozenset(
    {"team", "rep", "segment", "geo", "industry", "deal_type", "custom"}
)
VALID_CLEAR_MODES: frozenset[str] = frozenset({"auto", "revert_to_hubspot", "tombstone"})

HIERARCHY_DIMENSION_KEY_PREFIX = "hierarchy:"


@dataclass(frozen=True)
class GoalMetricSpec:
    """Canonical metadata and validation rules for a goal metric."""

    key: str
    label: str
    unit: GoalMetricUnit
    additive: bool
    max_value: Decimal | None = None
    max_decimals: int = 4
    whole_only: bool = False


GOAL_METRIC_CATALOG: dict[str, GoalMetricSpec] = {
    "closed_won": GoalMetricSpec(
        key="closed_won",
        label="Closed won",
        unit="$",
        additive=True,
        max_decimals=4,
        whole_only=False,
    ),
    "pipeline_created": GoalMetricSpec(
        key="pipeline_created",
        label="Pipeline created",
        unit="$",
        additive=True,
        max_decimals=4,
        whole_only=False,
    ),
    "win_rate": GoalMetricSpec(
        key="win_rate",
        label="Win rate",
        unit="%",
        additive=False,
        max_value=Decimal("100"),
        max_decimals=4,
        whole_only=False,
    ),
    "nrr": GoalMetricSpec(
        key="nrr",
        label="NRR",
        unit="%",
        additive=False,
        max_value=None,
        max_decimals=4,
        whole_only=False,
    ),
    "acv": GoalMetricSpec(
        key="acv",
        label="ACV",
        unit="$",
        additive=False,
        max_decimals=4,
        whole_only=False,
    ),
    "deals_won": GoalMetricSpec(
        key="deals_won",
        label="Deals won",
        unit="#",
        additive=True,
        max_decimals=0,
        whole_only=True,
    ),
}

# Bare shorthand aliases mapped to canonical metric keys with explicit binding receipts.
GOAL_METRIC_ALIASES: dict[str, str] = {
    "bookings": "closed_won",
    "revenue": "closed_won",
    "quota": "closed_won",
}

NON_ADDITIVE_GOAL_METRICS: frozenset[str] = frozenset(
    key for key, spec in GOAL_METRIC_CATALOG.items() if not spec.additive
)


def hierarchy_dimension_key(program_slug: str = "default") -> str:
    """Build the canonical `dimension_key` for a forecast hierarchy node target."""
    slug = str(program_slug or "default").strip().lower() or "default"
    return f"{HIERARCHY_DIMENSION_KEY_PREFIX}{slug}"


@dataclass(frozen=True)
class GoalRow:
    period: str
    dimension_type: GoalDimensionType
    dimension_value: str
    amount: Decimal | None
    metric: str = "closed_won"
    dimension_key: str = ""
    pipeline_id: str | None = None
    source: GoalSourceTag = "runtime"
    citation_note: str | None = None
    is_deleted: bool = False


@dataclass(frozen=True)
class GoalSliceChange:
    """Single upsert (`amount` > 0) or clear (`amount is None`) entry in a partial slice save."""

    period: str
    dimension_type: GoalDimensionType
    dimension_value: str
    amount: Decimal | None = None
    metric: str = "closed_won"
    dimension_key: str = ""
    pipeline_id: str | None = None
    source: GoalSourceTag = "runtime"
    citation_note: str | None = None
    clear_mode: ClearMode = "auto"


@dataclass(frozen=True)
class GoalBatch:
    source: GoalSourceTag
    observed_at: datetime
    rows: tuple[GoalRow, ...]
    note: str | None = None


@runtime_checkable
class GoalsProvider(Protocol):
    """Supplies dimensional goals into Core's unified versioned goal store."""

    provider_id: str
    source_tag: GoalSourceTag
    precedence: int  # Higher wins per (dimension, period, metric, pipeline_id)
    supports_write: bool

    def load_goals(self, team_id: UUID, *, period: str | None = None) -> GoalBatch: ...

    def write_goals(
        self,
        team_id: UUID,
        rows: tuple[GoalRow, ...],
        *,
        actor_email: str | None,
        note: str | None = None,
    ) -> int: ...
