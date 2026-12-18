"""Schema & live data discovery for `inspect_workspace` over ABI v1.0 (`forkops_query.v_*`)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from forkops_core import ABI_VERSION
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import (
    CANONICAL_VIEWS,
    QuerySpec,
    execute_queries,
    execute_query,
    normalize_row_scope,
)
from forkops_core.mcp.semantic_service import get_workspace_profile
from forkops_core.mcp.sync_refresh import check_refresh_status
from forkops_core.mcp.untrusted import attach_untrusted_boundary
from forkops_core.packages.access import AccessDeniedError


def resolve_workspace_scope(
    reader: Reader,
    *,
    allow_blank_active_grant: bool = False,
) -> dict[str, str]:
    """Resolve effective row_scope for workspace-level tools (`inspect_workspace`, `get_goals`).

    - Owners, Members, and Demo sessions honor `reader.row_scope` directly (Members still
      enforce Member Quota Visibility / subtree privacy inside `forkops_query.v_*`).
    - Non-demo `viewer` actors with blank `reader.row_scope` (e.g. Cloud OAuth actors whose
      `row_scope` lives per-package in `public.package_members`) inherit their unambiguous active
      `package_members.row_scope` (matched by `user_id` OR `member_email`), and ALWAYS fail
      closed when identity is missing, no active grants exist (including revoked), or multiple
      conflicting grants exist.
    - When a viewer has active grant(s) that are all explicitly blank `{}`, `allow_blank_active_grant=True`
      permits `get_goals` (where `v_goals` still enforces Member Quota Visibility), whereas
      `inspect_workspace` (`allow_blank_active_grant=False`) fails closed.
    - Likewise, when `allow_blank_active_grant=True`, a workspace-wide viewer who has ZERO
      `public.package_members` rows (of any status — never widening a revoked package grant)
      and holds an active `role='viewer'` row in `public.workspace_memberships` (when that
      host table exists and is readable) is permitted blank `{}` scope for `get_goals`, where
      PostgreSQL `v_goals` strictly enforces Member Quota Visibility (team aggregate + own rep
      quota only; zero peer quotas). `inspect_workspace` (`allow_blank_active_grant=False`)
      remains strictly fail-closed.
    """
    scope = normalize_row_scope(getattr(reader, "row_scope", None))
    is_demo = bool(getattr(reader.actor, "is_demo", False))
    if reader.actor_role == "owner" or is_demo or scope:
        return scope

    conn = getattr(reader, "conn", None)
    if reader.actor_role != "viewer" or conn is None:
        return scope

    actor_user_id = getattr(reader, "user_id", None) or getattr(reader.actor, "actor_user_id", None)
    actor_email = (reader.actor_email or "").strip().lower() or None
    if actor_user_id is None and actor_email is None:
        raise AccessDeniedError("Viewer workspace access requires an authenticated identity or explicit row_scope.")

    rows = conn.execute(
        """
        SELECT row_scope
        FROM public.package_members
        WHERE team_id = %s
          AND status = 'active'
          AND (
            (%s::uuid IS NOT NULL AND user_id = %s::uuid)
            OR (%s::text IS NOT NULL AND member_email = %s::text)
          )
        """,
        (reader.team_id, actor_user_id, actor_user_id, actor_email, actor_email),
    ).fetchall()
    if not rows:
        if allow_blank_active_grant and actor_user_id is not None:
            any_pkg_grant = conn.execute(
                """
                SELECT 1
                FROM public.package_members
                WHERE team_id = %s
                  AND (
                    (%s::uuid IS NOT NULL AND user_id = %s::uuid)
                    OR (%s::text IS NOT NULL AND member_email = %s::text)
                  )
                LIMIT 1
                """,
                (reader.team_id, actor_user_id, actor_user_id, actor_email, actor_email),
            ).fetchone()
            if any_pkg_grant is None:
                ws_table = conn.execute(
                    """
                    SELECT CASE
                      WHEN to_regclass('public.workspace_memberships') IS NOT NULL
                      THEN has_table_privilege(current_user, 'public.workspace_memberships', 'SELECT')
                      ELSE FALSE
                    END AS readable
                    """
                ).fetchone()
                if ws_table and ws_table.get("readable"):
                    ws_viewer = conn.execute(
                        """
                        SELECT 1
                        FROM public.workspace_memberships
                        WHERE team_id = %s
                          AND user_id = %s::uuid
                          AND role = 'viewer'
                        LIMIT 1
                        """,
                        (reader.team_id, actor_user_id),
                    ).fetchone()
                    if ws_viewer is not None:
                        return {}
        raise AccessDeniedError("Viewer has no active package grants permitting workspace access.")

    normalized_grants = [
        normalize_row_scope(r.get("row_scope")) if isinstance(r.get("row_scope"), Mapping) else {}
        for r in rows
    ]
    unique_scopes = {tuple(sorted(g.items())) for g in normalized_grants}
    if len(unique_scopes) == 1:
        only_scope = dict(next(iter(unique_scopes)))
        if only_scope:
            return only_scope
        if allow_blank_active_grant:
            return {}
        raise AccessDeniedError("Viewer workspace inspection requires explicit row_scope or owner role.")

    raise AccessDeniedError(
        "Viewer has multiple distinct package row scopes; inspect a specific package via run_package."
    )


def _deal_matches_scope(deal: Mapping[str, Any], scope: Mapping[str, str]) -> bool:
    if not scope:
        return True
    owner_filter = scope.get("owner_email")
    if owner_filter:
        deal_owner = str(deal.get("owner_email") or "").strip().lower()
        if deal_owner != owner_filter.lower():
            return False
    seg_filter = scope.get("segment")
    if seg_filter:
        deal_seg = str(deal.get("segment") or "").strip().lower()
        if deal_seg != seg_filter.lower():
            return False
    pipe_filter = scope.get("pipeline_id")
    if pipe_filter:
        deal_pipe = str(deal.get("pipeline_id") or "").strip() or "default"
        if deal_pipe != pipe_filter:
            return False
    return True


def _goal_matches_visibility(
    row: Mapping[str, Any],
    *,
    actor_role: str,
    actor_email: str | None,
    scope: Mapping[str, str],
) -> bool:
    dim_type = str(row.get("dimension_type") or "").strip().lower()
    dim_val = str(row.get("dimension_value") or "").strip().lower()
    pipe_val = str(row.get("pipeline_id") or "").strip() or "default"

    scope_pipe = scope.get("pipeline_id") or ""
    if scope_pipe and pipe_val != scope_pipe:
        return False

    scope_seg = (scope.get("segment") or "").strip().lower()
    if scope_seg and not (dim_type == "segment" and dim_val == scope_seg):
        return False

    scope_owner = (scope.get("owner_email") or "").strip().lower()
    if scope_owner:
        return dim_type == "rep" and dim_val == scope_owner
    if scope_seg:
        return True
    if actor_role == "owner":
        return True
    norm_email = (actor_email or "").strip().lower()
    return dim_type == "team" or (dim_type == "rep" and bool(norm_email) and dim_val == norm_email)


def inspect_workspace(
    reader: Reader,
    *,
    include_samples: bool = False,
) -> dict[str, Any]:
    """Return ABI v1.0 views, semantic profile, pipelines, custom fields, and scoped data counts."""
    effective_scope = resolve_workspace_scope(reader, allow_blank_active_grant=False)
    profile = get_workspace_profile(reader)
    freshness = check_refresh_status(reader)

    field_catalog = reader.rows("workspace_field_catalog")
    custom_fields: list[dict[str, Any]] = []
    if field_catalog:
        for row in field_catalog[:100]:
            custom_fields.append(
                {
                    "object_type": row.get("object_type"),
                    "property_name": row.get("property_name"),
                    "label": row.get("label"),
                    "field_type": row.get("field_type"),
                    "is_custom": bool(row.get("is_custom")),
                    "fill_rate": float(row["fill_rate"]) if row.get("fill_rate") is not None else None,
                }
            )

    view_columns: dict[str, list[str]] = {}
    sample_deals: list[dict[str, Any]] = []
    live_tracking_since: str | None = None

    if getattr(reader, "conn", None) is not None:
        # Execute ALL counts, distributions, and samples strictly through ABI v1.0
        # security-barrier views (`forkops_query.v_*`) so row_scope and Member Quota
        # Visibility are enforced inside PostgreSQL as `forkops_package_reader`.
        specs: list[QuerySpec] = [
            QuerySpec(name="deals_count", sql="SELECT COUNT(*)::int AS cnt FROM v_deals"),
            QuerySpec(name="companies_count", sql="SELECT COUNT(*)::int AS cnt FROM v_companies"),
            QuerySpec(name="snapshots_count", sql="SELECT COUNT(*)::int AS cnt FROM v_snapshots"),
            QuerySpec(name="goals_count", sql="SELECT COUNT(*)::int AS cnt FROM v_goals"),
            QuerySpec(
                name="reps_count",
                sql="SELECT COUNT(DISTINCT lower(owner_email))::int AS cnt FROM v_deals WHERE owner_email IS NOT NULL",
            ),
            QuerySpec(
                name="by_stage",
                sql=(
                    "SELECT COALESCE(NULLIF(btrim(dealstage), ''), 'unknown') AS k, COUNT(*)::int AS cnt "
                    "FROM v_deals GROUP BY 1 ORDER BY 2 DESC, 1 ASC LIMIT 20"
                ),
            ),
            QuerySpec(
                name="by_pipeline",
                sql=(
                    "SELECT COALESCE(NULLIF(btrim(pipeline_id), ''), 'default') AS k, COUNT(*)::int AS cnt "
                    "FROM v_deals GROUP BY 1 ORDER BY 2 DESC, 1 ASC LIMIT 10"
                ),
            ),
            QuerySpec(
                name="by_deal_type",
                sql=(
                    "SELECT COALESCE(NULLIF(btrim(dealtype), ''), 'unspecified') AS k, COUNT(*)::int AS cnt "
                    "FROM v_deals GROUP BY 1 ORDER BY 2 DESC, 1 ASC LIMIT 10"
                ),
            ),
            QuerySpec(
                name="live_tracking_since",
                sql="SELECT MIN(valid_from) AS earliest FROM v_deal_timeline WHERE basis = 'live'",
            ),
        ]
        if include_samples:
            specs.append(
                QuerySpec(
                    name="sample_deals",
                    sql=(
                        "SELECT hubspot_id, dealname AS name, dealstage AS stage, "
                        "effective_amount AS amount, closedate, owner_email, pipeline_id "
                        "FROM v_deals ORDER BY closedate DESC NULLS LAST, hubspot_id ASC LIMIT 5"
                    ),
                )
            )
        q_results = {
            r.name: r
            for r in execute_queries(
                reader,
                specs,
                row_scope=effective_scope,
                max_queries=len(specs),
            )
        }
        deals_count = int((q_results["deals_count"].rows or [{"cnt": 0}])[0]["cnt"])
        companies_count = int((q_results["companies_count"].rows or [{"cnt": 0}])[0]["cnt"])
        snapshots_count = int((q_results["snapshots_count"].rows or [{"cnt": 0}])[0]["cnt"])
        goals_count = int((q_results["goals_count"].rows or [{"cnt": 0}])[0]["cnt"])
        if reader.actor_role == "owner" and not effective_scope:
            reps_count = len(reader.rows("reps"))
        else:
            reps_count = int((q_results["reps_count"].rows or [{"cnt": 0}])[0]["cnt"])

        by_stage = {str(r["k"]): int(r["cnt"]) for r in q_results["by_stage"].rows}
        by_pipeline = {str(r["k"]): int(r["cnt"]) for r in q_results["by_pipeline"].rows}
        by_deal_type = {str(r["k"]): int(r["cnt"]) for r in q_results["by_deal_type"].rows}
        raw_earliest = (q_results["live_tracking_since"].rows or [{}])[0].get("earliest")
        if isinstance(raw_earliest, datetime):
            dt_utc = raw_earliest.astimezone(UTC) if raw_earliest.tzinfo is not None else raw_earliest.replace(tzinfo=UTC)
            live_tracking_since = dt_utc.isoformat()
        elif isinstance(raw_earliest, str) and raw_earliest.strip():
            parsed = datetime.fromisoformat(raw_earliest.strip().replace("Z", "+00:00"))
            dt_utc = parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
            live_tracking_since = dt_utc.isoformat()

        if include_samples:
            for d in q_results["sample_deals"].rows:
                sample_deals.append(
                    {
                        "hubspot_id": d.get("hubspot_id"),
                        "name": d.get("name"),
                        "stage": d.get("stage"),
                        "amount": str(d.get("amount")) if d.get("amount") is not None else None,
                        "closedate": str(d.get("closedate")) if d.get("closedate") is not None else None,
                        "owner_email": d.get("owner_email"),
                        "pipeline_id": d.get("pipeline_id"),
                    }
                )

        if not custom_fields and deals_count > 0:
            rf_res = execute_query(
                reader,
                "SELECT revenue_fields FROM v_deals LIMIT 500",
                max_rows=500,
                row_scope=effective_scope,
            )
            key_counts: Counter[str] = Counter()
            for d in rf_res.rows:
                rf = d.get("revenue_fields")
                if isinstance(rf, dict):
                    for k, v in rf.items():
                        if v is not None and v != "":
                            key_counts[k] += 1
            total = max(len(rf_res.rows), 1)
            for key, cnt in key_counts.most_common(40):
                custom_fields.append(
                    {
                        "object_type": "deals",
                        "property_name": key,
                        "label": key.replace("_", " ").title(),
                        "field_type": "string",
                        "is_custom": False,
                        "fill_rate": round(cnt / total, 4),
                    }
                )

        col_rows = reader.conn.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'forkops_query'
            ORDER BY table_name, ordinal_position
            """
        ).fetchall()
        for r in col_rows:
            tname = str(r["table_name"])
            if tname in CANONICAL_VIEWS:
                view_columns.setdefault(tname, []).append(str(r["column_name"]))
    else:
        # In-memory Demo / offline mode: enforce identical row_scope & Member Quota Visibility filters.
        deals = [d for d in reader.rows("deals") if _deal_matches_scope(d, effective_scope)]
        all_companies = reader.rows("companies")
        if effective_scope:
            scoped_cids = {
                str(
                    d.get("primary_company_id")
                    or (d.get("revenue_fields") or {}).get("primary_company_id")
                    or ""
                ).strip()
                for d in deals
            } - {""}
            companies = [c for c in all_companies if str(c.get("hubspot_id") or "") in scoped_cids]
            reps_count = len({str(d.get("owner_email") or "").strip().lower() for d in deals if d.get("owner_email")})
        else:
            companies = all_companies
            reps_count = len(reader.rows("reps"))

        snapshots = reader.rows("snapshots")
        active_ids = {(g["version_id"], g["row_id"]) for g in reader.rows("goal_active")}
        visible_goals = [
            r
            for r in reader.rows("goal_version_rows")
            if (r["version_id"], r["row_id"]) in active_ids
            and _goal_matches_visibility(
                r,
                actor_role=reader.actor_role,
                actor_email=reader.actor_email,
                scope=effective_scope,
            )
        ]

        deals_count = len(deals)
        companies_count = len(companies)
        snapshots_count = len(snapshots)
        goals_count = len(visible_goals)

        stage_counts = Counter(str(d.get("stage") or d.get("dealstage") or "unknown") for d in deals)
        pipeline_counts = Counter(str(d.get("pipeline_id") or "default") for d in deals)
        deal_type_counts = Counter(str(d.get("dealtype") or "unspecified") for d in deals)
        by_stage = dict(stage_counts.most_common(20))
        by_pipeline = dict(pipeline_counts.most_common(10))
        by_deal_type = dict(deal_type_counts.most_common(10))

        if not custom_fields and deals:
            key_counts = Counter()
            for d in deals:
                rf = d.get("revenue_fields")
                if isinstance(rf, dict):
                    for k, v in rf.items():
                        if v is not None and v != "":
                            key_counts[k] += 1
            total = max(len(deals), 1)
            for key, cnt in key_counts.most_common(40):
                custom_fields.append(
                    {
                        "object_type": "deals",
                        "property_name": key,
                        "label": key.replace("_", " ").title(),
                        "field_type": "string",
                        "is_custom": False,
                        "fill_rate": round(cnt / total, 4),
                    }
                )

        if include_samples and deals:
            sample_deals = [
                {
                    "hubspot_id": d.get("hubspot_id"),
                    "name": d.get("name") or d.get("dealname"),
                    "stage": d.get("stage") or d.get("dealstage"),
                    "amount": str(d.get("amount")) if d.get("amount") is not None else None,
                    "closedate": str(d.get("closedate")) if d.get("closedate") is not None else None,
                    "owner_email": d.get("owner_email"),
                    "pipeline_id": d.get("pipeline_id"),
                }
                for d in deals[:5]
            ]

    out: dict[str, Any] = {
        "abi_version": ABI_VERSION,
        "team_id": str(reader.team_id),
        "is_demo": bool(getattr(reader.actor, "is_demo", False)),
        "actor_role": reader.actor_role,
        "row_scope": dict(effective_scope),
        "semantic_profile": profile,
        "freshness": freshness,
        "live_tracking_since": live_tracking_since,
        "counts": {
            "deals": deals_count,
            "companies": companies_count,
            "reps": reps_count,
            "snapshots": snapshots_count,
            "active_goals": goals_count,
        },
        "distributions": {
            "by_stage": by_stage,
            "by_pipeline": by_pipeline,
            "by_deal_type": by_deal_type,
        },
        "custom_fields": custom_fields,
        "canonical_views": sorted(CANONICAL_VIEWS),
    }
    if view_columns:
        out["view_columns"] = view_columns
    untrusted_fields = ["custom_fields[].label", "custom_fields[].property_name", "distributions"]
    if include_samples and sample_deals:
        out["sample_deals"] = sample_deals
        untrusted_fields.extend(["sample_deals[].name", "sample_deals[].owner_email", "sample_deals[].stage"])
    attach_untrusted_boundary(out, fields=untrusted_fields)
    return out
