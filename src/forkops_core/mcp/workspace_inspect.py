"""Schema & live data discovery for `inspect_workspace` over ABI v1.0 (`forkops_query.v_*`)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from forkops_core import ABI_VERSION
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import CANONICAL_VIEWS
from forkops_core.mcp.semantic_service import get_workspace_profile
from forkops_core.mcp.sync_refresh import check_refresh_status


def inspect_workspace(
    reader: Reader,
    *,
    include_samples: bool = False,
) -> dict[str, Any]:
    """Return ABI v1.0 views, semantic profile, pipelines, custom fields, and data counts."""
    profile = get_workspace_profile(reader)
    freshness = check_refresh_status(reader)

    deals = reader.rows("deals")
    companies = reader.rows("companies")
    reps = reader.rows("reps")
    snapshots = reader.rows("snapshots")
    field_catalog = reader.rows("workspace_field_catalog")
    active_goals = reader.rows("goal_active")

    stage_counts = Counter(str(d.get("stage") or d.get("dealstage") or "unknown") for d in deals)
    pipeline_counts = Counter(str(d.get("pipeline_id") or "default") for d in deals)
    deal_type_counts = Counter(str(d.get("dealtype") or "unspecified") for d in deals)

    # Discover custom fields either from catalog or from non-null keys in revenue_fields.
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
    else:
        key_counts: Counter[str] = Counter()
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

    view_columns: dict[str, list[str]] = {}
    if getattr(reader, "conn", None) is not None:
        rows = reader.conn.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'forkops_query'
            ORDER BY table_name, ordinal_position
            """
        ).fetchall()
        for r in rows:
            tname = str(r["table_name"])
            if tname in CANONICAL_VIEWS:
                view_columns.setdefault(tname, []).append(str(r["column_name"]))

    out: dict[str, Any] = {
        "abi_version": ABI_VERSION,
        "team_id": str(reader.team_id),
        "is_demo": bool(getattr(reader.actor, "is_demo", False)),
        "actor_role": reader.actor_role,
        "row_scope": dict(reader.row_scope),
        "semantic_profile": profile,
        "freshness": freshness,
        "counts": {
            "deals": len(deals),
            "companies": len(companies),
            "reps": len(reps),
            "snapshots": len(snapshots),
            "active_goals": len(active_goals),
        },
        "distributions": {
            "by_stage": dict(stage_counts.most_common(20)),
            "by_pipeline": dict(pipeline_counts.most_common(10)),
            "by_deal_type": dict(deal_type_counts.most_common(10)),
        },
        "custom_fields": custom_fields,
        "canonical_views": sorted(CANONICAL_VIEWS),
    }
    if view_columns:
        out["view_columns"] = view_columns
    if include_samples and deals:
        out["sample_deals"] = [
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
    return out
