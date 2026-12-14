"""Unified Versioned Dimensional Goals provider protocol (zero Google Sheets OAuth)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

GoalSourceTag = Literal["runtime", "file", "hubspot", "document", "demo"]
GoalDimensionType = Literal["team", "rep", "segment", "geo", "industry", "deal_type", "custom"]

VALID_GOAL_SOURCES: frozenset[str] = frozenset({"runtime", "file", "hubspot", "document", "demo"})
VALID_GOAL_DIMENSIONS: frozenset[str] = frozenset(
    {"team", "rep", "segment", "geo", "industry", "deal_type", "custom"}
)


@dataclass(frozen=True)
class GoalRow:
    period: str
    dimension_type: GoalDimensionType
    dimension_value: str
    amount: Decimal
    metric: str = "closed_won"
    dimension_key: str = ""
    pipeline_id: str | None = None
    source: GoalSourceTag = "runtime"
    citation_note: str | None = None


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
