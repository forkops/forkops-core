"""Runtime (`set_goals`) and read-only HubSpot native `GoalsProvider` implementations."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from forkops_core.goals.service import normalize_goal_amount, record_goal_version
from forkops_core.protocols.goals import GoalBatch, GoalRow, GoalSourceTag
from forkops_core.time import utcnow


class RuntimeGoalsProvider:
    """Highest-precedence GoalsProvider backed by Postgres `goal_versions`/`goal_active`."""

    provider_id = "runtime"
    source_tag: GoalSourceTag = "runtime"
    precedence = 100
    supports_write = True

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def load_goals(self, team_id: UUID, *, period: str | None = None) -> GoalBatch:
        if period:
            rows = self._conn.execute(
                """
                SELECT gvr.period, gvr.dimension_type, gvr.dimension_key, gvr.dimension_value,
                       gvr.metric, gvr.pipeline_id, gvr.amount, gvr.source, gvr.citation_note, gv.confirmed_at
                FROM public.goal_active ga
                JOIN public.goal_version_rows gvr
                  ON gvr.team_id = ga.team_id AND gvr.version_id = ga.version_id AND gvr.row_id = ga.row_id
                JOIN public.goal_versions gv
                  ON gv.team_id = gvr.team_id AND gv.version_id = gvr.version_id
                WHERE ga.team_id = %s
                  AND ga.period = %s
                  AND NOT ga.is_deleted
                  AND NOT gvr.is_deleted
                  AND gvr.amount IS NOT NULL
                ORDER BY gvr.period, gvr.dimension_type, gvr.dimension_value
                """,
                (team_id, period),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT gvr.period, gvr.dimension_type, gvr.dimension_key, gvr.dimension_value,
                       gvr.metric, gvr.pipeline_id, gvr.amount, gvr.source, gvr.citation_note, gv.confirmed_at
                FROM public.goal_active ga
                JOIN public.goal_version_rows gvr
                  ON gvr.team_id = ga.team_id AND gvr.version_id = ga.version_id AND gvr.row_id = ga.row_id
                JOIN public.goal_versions gv
                  ON gv.team_id = gvr.team_id AND gv.version_id = gvr.version_id
                WHERE ga.team_id = %s
                  AND NOT ga.is_deleted
                  AND NOT gvr.is_deleted
                  AND gvr.amount IS NOT NULL
                ORDER BY gvr.period, gvr.dimension_type, gvr.dimension_value
                """,
                (team_id,),
            ).fetchall()

        goal_rows = tuple(
            GoalRow(
                period=r["period"],
                dimension_type=r["dimension_type"],
                dimension_key=r["dimension_key"],
                dimension_value=r["dimension_value"],
                metric=r["metric"],
                pipeline_id=r["pipeline_id"],
                amount=normalize_goal_amount(r["amount"], metric=r["metric"], allow_zero=True),
                source=r["source"],
                citation_note=r["citation_note"],
            )
            for r in rows
        )
        observed = max((r["confirmed_at"] for r in rows), default=utcnow())
        return GoalBatch(source="runtime", observed_at=observed, rows=goal_rows)

    def write_goals(
        self,
        team_id: UUID,
        rows: tuple[GoalRow, ...],
        *,
        actor_email: str | None,
        note: str | None = None,
    ) -> int:
        return record_goal_version(
            self._conn,
            team_id,
            rows,
            source="runtime",
            actor_email=actor_email,
            note=note,
        )


class HubSpotNativeGoalsProvider:
    """Lowest-precedence read-only GoalsProvider mirroring `public.hubspot_goal_targets`."""

    provider_id = "hubspot_native"
    source_tag: GoalSourceTag = "hubspot"
    precedence = 10
    supports_write = False

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def load_goals(self, team_id: UUID, *, period: str | None = None) -> GoalBatch:
        if period:
            rows = self._conn.execute(
                """
                SELECT
                  btrim(period) AS period,
                  NULLIF(lower(btrim(COALESCE(owner_email, ''))), '') AS owner_email,
                  NULLIF(btrim(COALESCE(pipeline_id, '')), '') AS pipeline_id,
                  lower(btrim(COALESCE(metric, 'closed_won'))) AS metric,
                  pg_catalog.trim_scale(SUM(target_amount)) AS target_amount,
                  MAX(synced_at) AS synced_at
                FROM public.hubspot_goal_targets
                WHERE team_id = %s
                  AND btrim(period) = %s
                  AND target_amount IS NOT NULL
                  AND target_amount > 0
                GROUP BY
                  btrim(period),
                  NULLIF(lower(btrim(COALESCE(owner_email, ''))), ''),
                  NULLIF(btrim(COALESCE(pipeline_id, '')), ''),
                  lower(btrim(COALESCE(metric, 'closed_won')))
                ORDER BY period, owner_email NULLS FIRST
                """,
                (team_id, period.strip()),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT
                  btrim(period) AS period,
                  NULLIF(lower(btrim(COALESCE(owner_email, ''))), '') AS owner_email,
                  NULLIF(btrim(COALESCE(pipeline_id, '')), '') AS pipeline_id,
                  lower(btrim(COALESCE(metric, 'closed_won'))) AS metric,
                  pg_catalog.trim_scale(SUM(target_amount)) AS target_amount,
                  MAX(synced_at) AS synced_at
                FROM public.hubspot_goal_targets
                WHERE team_id = %s
                  AND NULLIF(btrim(COALESCE(period, '')), '') IS NOT NULL
                  AND target_amount IS NOT NULL
                  AND target_amount > 0
                GROUP BY
                  btrim(period),
                  NULLIF(lower(btrim(COALESCE(owner_email, ''))), ''),
                  NULLIF(btrim(COALESCE(pipeline_id, '')), ''),
                  lower(btrim(COALESCE(metric, 'closed_won')))
                ORDER BY period, owner_email NULLS FIRST
                """,
                (team_id,),
            ).fetchall()

        goal_rows = tuple(
            GoalRow(
                period=r["period"],
                dimension_type="rep" if (r.get("owner_email") or "").strip() else "team",
                dimension_key="",
                dimension_value=(r["owner_email"].strip().lower() if (r.get("owner_email") or "").strip() else "team"),
                metric=(r.get("metric") or "closed_won").strip().lower(),
                pipeline_id=(r.get("pipeline_id") or "").strip() or None,
                amount=normalize_goal_amount(r["target_amount"], metric=(r.get("metric") or "closed_won")),
                source="hubspot",
            )
            for r in rows
        )
        observed = max((r["synced_at"] for r in rows), default=utcnow())
        return GoalBatch(source="hubspot", observed_at=observed, rows=goal_rows)

    def write_goals(
        self,
        team_id: UUID,
        rows: tuple[GoalRow, ...],
        *,
        actor_email: str | None,
        note: str | None = None,
    ) -> int:
        del team_id, rows, actor_email, note
        raise NotImplementedError("HubSpotNativeGoalsProvider is strictly read-only.")
