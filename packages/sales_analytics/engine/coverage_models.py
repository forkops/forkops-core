"""Pydantic models for pipeline_coverage@v1 structured MCP output."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

DEFINITION_VERSION = "sales_analytics@v1"

TABLE_COLUMNS = [
    "rep",
    "quota",
    "closed_won_to_date",
    "remaining_quota",
    "open_pipeline",
    "coverage",
    "stlq_coverage",
    "coverage_delta",
    "stlq_final_attainment",
    "stlq_conversion",
    "implied_attainment",
]


class SnapshotMeta(BaseModel):
    snapshot_id: str | int
    taken_at: str
    is_demo: bool
    label: str | None = None


class CoverageRow(BaseModel):
    """One rep or the team row of the coverage vs STLQ table."""

    rep: str
    name: str
    scope: Literal["rep", "team"]
    quota: float | None = None
    closed_won_to_date: float = 0.0
    remaining_quota: float | None = None
    open_pipeline: float = 0.0
    coverage: float | None = None
    coverage_x: float | None = None
    stlq_quota: float | None = None
    stlq_closed_won_to_date: float | None = None
    stlq_remaining_quota: float | None = None
    stlq_open_pipeline: float | None = None
    stlq_coverage: float | None = None
    stlq_coverage_x: float | None = None
    coverage_delta: float | None = None
    coverage_delta_x: float | None = None
    stlq_final_closed_won: float | None = None
    stlq_final_attainment: float | None = None
    stlq_final_attainment_pct: float | None = None
    stlq_conversion: float | None = None
    stlq_conversion_pct: float | None = None
    implied_closed_won: float | None = None
    implied_attainment: float | None = None
    implied_attainment_pct: float | None = None
    status: str
    reason: str | None = None
    reasons: list[str] = Field(default_factory=list)
    citation: str = DEFINITION_VERSION
    parent: str | None = None


class TeamMember(BaseModel):
    name: str
    email: str


class TeamInfo(BaseModel):
    members: list[TeamMember]
    quota_total: float | None = None
    closed_won_to_date: float = 0.0
    open_pipeline: float = 0.0
    remaining_quota: float | None = None
    reason: str


class NonTeamRep(BaseModel):
    email: str
    name: str | None = None
    reason: str


class LineageBucket(BaseModel):
    ids: list[str]
    count: int
    amount: float


class Lineage(BaseModel):
    open_pipeline: LineageBucket
    closed_won_to_date: LineageBucket
    stlq_open_pipeline: LineageBucket
    stlq_closed_won_to_date: LineageBucket
    stlq_converted: LineageBucket
    stlq_not_converted: LineageBucket
    stlq_final_closed_won: LineageBucket


class ContextBlock(BaseModel):
    version: str
    package: str
    parent: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)
    formula_set: str | None = None
    scope: str
    scope_note: str | None = None
    team_note: str | None = None
    snapshot_note: str | None = None
    freshness_note: str | None = None
    guidance: list[str] = Field(default_factory=list)


class CoverageVsStlqResult(BaseModel):
    """Structured table: pipeline coverage vs same time last quarter."""

    definition_version: str = DEFINITION_VERSION
    citation: str = DEFINITION_VERSION
    parent: str | None = None
    quarter: str
    prior_quarter: str
    as_of: str
    day_of_quarter: int
    stlq_date: str
    prior_quarter_end: str
    scope: str = "all"
    columns: list[str] = Field(default_factory=lambda: list(TABLE_COLUMNS))
    rows: list[CoverageRow]
    table_markdown: str
    snapshot: SnapshotMeta
    stlq_snapshot: SnapshotMeta
    stlq_final_snapshot: SnapshotMeta
    team: TeamInfo
    non_team_reps: list[NonTeamRep] = Field(default_factory=list)
    lineage: Lineage
    lineage_by_rep: dict[str, Lineage] = Field(default_factory=dict)
    context: ContextBlock
    freshness: dict[str, str | bool | None] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
