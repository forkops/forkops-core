"""Git-native `goals.yaml` / `goals.csv` GoalsProvider (zero Google Sheets OAuth)."""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from forkops_core.goals.service import GoalValidationError, normalize_goal_amount, resolve_goal_metric
from forkops_core.protocols.goals import GoalBatch, GoalRow, GoalSourceTag
from forkops_core.time import utcnow


def _row_from_mapping(item: Mapping[str, Any]) -> GoalRow:
    dim_type_raw = str(item.get("dimension_type") or "").strip().lower()
    if not dim_type_raw:
        if item.get("rep_email"):
            dim_type_raw = "rep"
        elif str(item.get("subject") or "").strip().lower() == "team":
            dim_type_raw = "team"
        else:
            dim_type_raw = "rep"
    dim_value = str(
        item.get("dimension_value")
        or item.get("rep_email")
        or item.get("subject")
        or ("team" if dim_type_raw == "team" else "")
    ).strip()
    period = str(item.get("period") or item.get("quarter") or "").strip()
    metric, _ = resolve_goal_metric(item.get("metric"))
    dim_key = str(item.get("dimension_key") or "").strip()
    pipeline_id = str(item.get("pipeline_id") or "").strip() or None
    amount = normalize_goal_amount(item.get("amount"), metric=metric)
    return GoalRow(
        period=period,
        dimension_type=dim_type_raw,  # type: ignore[arg-type]
        dimension_key=dim_key,
        dimension_value=dim_value,
        metric=metric,
        pipeline_id=pipeline_id,
        amount=amount,
        source="file",
        citation_note=str(item.get("citation_note") or "").strip() or None,
    )


def parse_goals_yaml(text: str) -> tuple[GoalRow, ...]:
    parsed = yaml.safe_load(text)
    if parsed is None:
        return ()
    if isinstance(parsed, Mapping) and isinstance(parsed.get("goals"), list):
        items = parsed["goals"]
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise GoalValidationError("goals.yaml must be a list of goal entries or a mapping with a 'goals' list")
    rows: list[GoalRow] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            raise GoalValidationError("Each goals.yaml entry must be a YAML mapping")
        rows.append(_row_from_mapping(entry))
    return tuple(rows)


def parse_goals_csv(text: str) -> tuple[GoalRow, ...]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        return ()
    rows: list[GoalRow] = []
    for raw in reader:
        cleaned = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
        if not any(cleaned.values()):
            continue
        rows.append(_row_from_mapping(cleaned))
    return tuple(rows)


class FileGoalsProvider:
    """Loads dimensional goals from versioned Git files (`goals.yaml` or `goals.csv`)."""

    provider_id = "file"
    source_tag: GoalSourceTag = "file"
    precedence = 90
    supports_write = False

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def load_goals(self, team_id: UUID, *, period: str | None = None) -> GoalBatch:
        del team_id
        if not self.path.is_file():
            raise FileNotFoundError(f"Goals file not found: {self.path}")
        raw_text = self.path.read_text(encoding="utf-8")
        suffix = self.path.suffix.lower()
        if suffix in {".yaml", ".yml"}:
            rows = parse_goals_yaml(raw_text)
        elif suffix == ".csv":
            rows = parse_goals_csv(raw_text)
        else:
            raise GoalValidationError(f"Unsupported goals file format {suffix!r}; use .yaml, .yml, or .csv")

        if period:
            rows = tuple(r for r in rows if r.period == period)
        return GoalBatch(source="file", observed_at=utcnow(), rows=rows, note=f"Loaded from {self.path.name}")

    def write_goals(
        self,
        team_id: UUID,
        rows: tuple[GoalRow, ...],
        *,
        actor_email: str | None,
        note: str | None = None,
    ) -> int:
        del team_id, rows, actor_email, note
        raise NotImplementedError("Edit goals.yaml / goals.csv directly in Git and sync via RuntimeGoalsProvider.")
