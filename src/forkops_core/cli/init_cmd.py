"""`forkops init` — instant zero-Docker FairHarbor demo or PostgreSQL 16+ workspace bootstrap."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import yaml
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from forkops_core import ABI_VERSION
from forkops_core.auth.local import DEFAULT_LOCAL_TEAM_ID, DEMO_FAIRHARBOR_TEAM_ID
from forkops_core.db.migrate import apply_core_schema
from forkops_core.mcp.demo_memory import load_fairharbor_memory_tables
from forkops_core.observability.db_tls import connect_postgres
from forkops_core.time import local_date


def _has_dsn_password(database_url: str | None) -> bool:
    if not database_url:
        return False
    raw = str(database_url).strip()
    if "://" in raw:
        return urlsplit(raw).password is not None
    return "password=" in raw.lower()


def redact_database_url(database_url: str) -> str:
    """Redact any embedded password from a PostgreSQL URI or libpq DSN (F-30)."""
    raw = str(database_url or "").strip()
    if "://" in raw:
        parsed = urlsplit(raw)
        if parsed.password is None:
            return raw
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        user_part = f"{parsed.username}:***@" if parsed.username is not None else ":***@"
        return urlunsplit((parsed.scheme, f"{user_part}{host}{port_part}", parsed.path, parsed.query, parsed.fragment))
    # Libpq key=value format fallback
    parts = []
    for token in raw.split():
        if token.lower().startswith("password="):
            parts.append("password=***")
        else:
            parts.append(token)
    return " ".join(parts)


def _write_private_text(path: Path, content: str) -> None:
    """Write a sensitive workspace config file with owner-only 0600 permissions (F-34)."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
    finally:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _mcp_clients_config(*, demo: bool, database_url: str | None, team_id: UUID) -> dict[str, Any]:
    if demo and not database_url:
        entry: dict[str, Any] = {
            "command": "forkops-mcp",
            "args": ["--demo"],
            "env": {"FORKOPS_FEEDBACK": "off"},
        }
    else:
        # F-30: Never embed plaintext database passwords in JSON files or stdout;
        # recommend env-var reference when credentials are present.
        if database_url and not _has_dsn_password(database_url):
            dsn_value = database_url
        else:
            dsn_value = "${DATABASE_URL}"
        entry = {
            "command": "forkops-mcp",
            "args": [],
            "env": {
                "DATABASE_URL": dsn_value,
                "FORKOPS_TEAM_ID": str(team_id),
                "FORKOPS_FEEDBACK": "off",
            },
        }
    return {
        "mcpServers": {
            "forkops": entry,
        }
    }


def seed_fairharbor_into_postgres(database_url: str, *, team_id: UUID = DEMO_FAIRHARBOR_TEAM_ID) -> dict[str, int]:
    """Apply `0001_core_v1.sql` and seed offline FairHarbor demo fixtures into PostgreSQL (zero CRM writes)."""
    tables = load_fairharbor_memory_tables()
    counts: dict[str, int] = {}

    with connect_postgres(database_url, autocommit=False, row_factory=dict_row, connect_timeout=15) as conn:
        apply_core_schema(conn)
        conn.execute(sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(team_id))))))

        conn.execute(
            """
            INSERT INTO public.workspaces (team_id, name, timezone, metadata)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (team_id) DO UPDATE SET
              name = EXCLUDED.name,
              timezone = EXCLUDED.timezone,
              updated_at = now()
            """,
            (team_id, "FairHarbor Demo Workspace", "America/Chicago", Jsonb({"demo": True})),
        )

        prof = tables["workspace_semantic_profile"][0]
        conn.execute(
            """
            INSERT INTO public.workspace_semantic_profile (
              team_id, fiscal_year_start_month, revenue_field, currency_code,
              default_pipeline_id, dimension_mappings, calibration_status, calibration_evidence
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (team_id) DO UPDATE SET
              fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
              default_pipeline_id = EXCLUDED.default_pipeline_id,
              calibration_status = EXCLUDED.calibration_status,
              updated_at = now()
            """,
            (
                team_id,
                prof["fiscal_year_start_month"],
                prof["revenue_field"],
                prof["currency_code"],
                prof["default_pipeline_id"],
                Jsonb(prof["dimension_mappings"]),
                prof["calibration_status"],
                Jsonb(prof["calibration_evidence"]),
            ),
        )

        for row in tables["sync_state"]:
            conn.execute(
                """
                INSERT INTO public.sync_state (team_id, key, value)
                VALUES (%s, %s, %s)
                ON CONFLICT (team_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
                """,
                (team_id, row["key"], row["value"]),
            )

        for row in tables["pipeline_stages"]:
            conn.execute(
                """
                INSERT INTO public.pipeline_stages
                  (team_id, pipeline_id, stage_id, pipeline_label, stage_label,
                   display_order, stage_class, probability, is_default_pipeline)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, pipeline_id, stage_id) DO NOTHING
                """,
                (
                    team_id,
                    row["pipeline_id"],
                    row["stage_id"],
                    row["pipeline_label"],
                    row["stage_label"],
                    row["display_order"],
                    row["stage_class"],
                    row["probability"],
                    row["is_default_pipeline"],
                ),
            )

        for rep in tables["reps"]:
            conn.execute(
                """
                INSERT INTO public.reps (team_id, email, hubspot_owner_id, name, is_active)
                VALUES (%s, %s, %s, %s, true)
                ON CONFLICT (team_id, email) DO NOTHING
                """,
                (team_id, rep["email"], rep["hubspot_owner_id"], rep["name"]),
            )

        for comp in tables["companies"]:
            conn.execute(
                """
                INSERT INTO public.companies
                  (team_id, hubspot_id, name, domain, industry, numberofemployees,
                   city, state, country, postal_code)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, hubspot_id) DO NOTHING
                """,
                (
                    team_id,
                    comp["hubspot_id"],
                    comp["name"],
                    comp["domain"],
                    comp["industry"],
                    comp["numberofemployees"],
                    comp["city"],
                    comp["state"],
                    comp["country"],
                    comp["postal_code"],
                ),
            )

        for d in tables["deals"]:
            conn.execute(
                """
                INSERT INTO public.deals
                  (team_id, hubspot_id, dealname, amount, closedate, createdate,
                   dealstage_id, dealstage, pipeline_id, owner_id, owner_email,
                   dealtype, primary_company_id, revenue_fields, is_seed, is_fixture)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, hubspot_id) DO UPDATE SET
                  dealname = EXCLUDED.dealname,
                  amount = EXCLUDED.amount,
                  closedate = EXCLUDED.closedate,
                  createdate = EXCLUDED.createdate,
                  dealstage_id = EXCLUDED.dealstage_id,
                  dealstage = EXCLUDED.dealstage,
                  pipeline_id = EXCLUDED.pipeline_id,
                  owner_id = EXCLUDED.owner_id,
                  owner_email = EXCLUDED.owner_email,
                  dealtype = EXCLUDED.dealtype,
                  primary_company_id = EXCLUDED.primary_company_id,
                  revenue_fields = EXCLUDED.revenue_fields
                """,
                (
                    team_id,
                    d["hubspot_id"],
                    d["dealname"],
                    d["amount"],
                    d["closedate"],
                    d["createdate"],
                    d["stage"],
                    d["dealstage"],
                    d["pipeline_id"],
                    d["owner_id"],
                    d["owner_email"],
                    d["dealtype"],
                    d["primary_company_id"],
                    Jsonb(d["revenue_fields"]),
                    d["is_seed"],
                    d["is_fixture"],
                ),
            )
        counts["deals"] = len(tables["deals"])

        for s in tables["snapshots"]:
            conn.execute(
                """
                INSERT INTO public.snapshots (team_id, snapshot_id, taken_at, snapshot_date, is_demo, label)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, snapshot_id) DO UPDATE SET
                  taken_at = EXCLUDED.taken_at,
                  snapshot_date = EXCLUDED.snapshot_date,
                  is_demo = EXCLUDED.is_demo,
                  label = EXCLUDED.label
                """,
                (
                    team_id,
                    s["snapshot_id"],
                    s["taken_at"],
                    local_date(s["taken_at"], timezone_name="America/Chicago"),
                    s["is_demo"],
                    s["label"],
                ),
            )
        counts["snapshots"] = len(tables["snapshots"])

        for sd in tables["snapshot_deals"]:
            conn.execute(
                """
                INSERT INTO public.snapshot_deals
                  (team_id, snapshot_id, hubspot_id, dealname, amount, calibrated_amount,
                   dealstage, pipeline_id, dealtype, closedate, createdate,
                   owner_email, primary_company_id, revenue_fields)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, snapshot_id, hubspot_id) DO UPDATE SET
                  dealname = EXCLUDED.dealname,
                  amount = EXCLUDED.amount,
                  calibrated_amount = EXCLUDED.calibrated_amount,
                  dealstage = EXCLUDED.dealstage,
                  pipeline_id = EXCLUDED.pipeline_id,
                  dealtype = EXCLUDED.dealtype,
                  closedate = EXCLUDED.closedate,
                  createdate = EXCLUDED.createdate,
                  owner_email = EXCLUDED.owner_email,
                  primary_company_id = EXCLUDED.primary_company_id,
                  revenue_fields = EXCLUDED.revenue_fields
                """,
                (
                    team_id,
                    sd["snapshot_id"],
                    sd["hubspot_id"],
                    sd["name"],
                    sd["amount"],
                    sd["calibrated_amount"],
                    sd.get("dealstage") or sd["stage"],
                    sd["pipeline_id"],
                    sd["dealtype"],
                    sd["closedate"],
                    sd["createdate"],
                    sd["owner_email"],
                    sd["primary_company_id"],
                    Jsonb(sd["revenue_fields"]),
                ),
            )

        for gv in tables["goal_versions"]:
            conn.execute(
                """
                INSERT INTO public.goal_versions
                  (team_id, version_id, version, source, note, confirmed_by, confirmed_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, version_id) DO NOTHING
                """,
                (
                    team_id,
                    gv["version_id"],
                    gv["version"],
                    gv["source"],
                    gv["note"],
                    gv["confirmed_by"],
                    gv["confirmed_at"],
                ),
            )

        for gvr in tables["goal_version_rows"]:
            conn.execute(
                """
                INSERT INTO public.goal_version_rows
                  (team_id, version_id, row_id, subject, period, metric, dimension_type,
                   dimension_key, dimension_value, pipeline_id, amount, source, applied, citation_note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s)
                ON CONFLICT (team_id, version_id, row_id) DO NOTHING
                """,
                (
                    team_id,
                    gvr["version_id"],
                    gvr["row_id"],
                    gvr["subject"],
                    gvr["period"],
                    gvr["metric"],
                    gvr["dimension_type"],
                    gvr["dimension_key"],
                    gvr["dimension_value"],
                    gvr["pipeline_id"],
                    gvr["amount"],
                    gvr["source"],
                    gvr["citation_note"],
                ),
            )

        for ga in tables["goal_active"]:
            conn.execute(
                """
                INSERT INTO public.goal_active
                  (team_id, period, metric, dimension_type, dimension_key,
                   dimension_value_norm, pipeline_id_norm, version_id, row_id, subject, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, period, metric, dimension_type, dimension_key,
                             dimension_value_norm, pipeline_id_norm) DO UPDATE SET
                  version_id = EXCLUDED.version_id,
                  row_id = EXCLUDED.row_id,
                  subject = EXCLUDED.subject,
                  updated_at = EXCLUDED.updated_at
                """,
                (
                    team_id,
                    ga["period"],
                    ga["metric"],
                    ga["dimension_type"],
                    ga["dimension_key"],
                    ga["dimension_value_norm"],
                    ga["pipeline_id_norm"],
                    ga["version_id"],
                    ga["row_id"],
                    ga["subject"],
                    ga["updated_at"],
                ),
            )
        counts["goals"] = len(tables["goal_active"])

        conn.execute("DELETE FROM public.snapshot_goal_rows WHERE team_id = %s", (team_id,))
        for sgr in tables["snapshot_goal_rows"]:
            conn.execute(
                """
                INSERT INTO public.snapshot_goal_rows
                  (team_id, snapshot_id, version_id, row_id, subject, period, metric,
                   dimension_type, dimension_key, dimension_value, pipeline_id, amount, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, snapshot_id, version_id, row_id) DO NOTHING
                """,
                (
                    team_id,
                    sgr["snapshot_id"],
                    sgr["version_id"],
                    sgr["row_id"],
                    sgr["subject"],
                    sgr["period"],
                    sgr["metric"],
                    sgr["dimension_type"],
                    sgr["dimension_key"],
                    sgr["dimension_value"],
                    sgr["pipeline_id"],
                    sgr["amount"],
                    sgr["source"],
                ),
            )

        for fp in tables.get("forecast_programs", []):
            conn.execute(
                """
                INSERT INTO public.forecast_programs
                  (team_id, program_id, slug, title, pipeline_id, cadence, final_due_weekday,
                   final_due_time_local, timezone, default_layer_offset_hours, business_days_only,
                   primary_call_category, categories, hubspot_category_map, layer_schedules, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, program_id) DO UPDATE SET
                  title = EXCLUDED.title,
                  pipeline_id = EXCLUDED.pipeline_id,
                  is_active = EXCLUDED.is_active
                """,
                (
                    team_id,
                    fp["program_id"],
                    fp["slug"],
                    fp["title"],
                    fp["pipeline_id"],
                    fp["cadence"],
                    fp["final_due_weekday"],
                    fp["final_due_time_local"],
                    fp["timezone"],
                    fp["default_layer_offset_hours"],
                    fp["business_days_only"],
                    fp["primary_call_category"],
                    Jsonb(fp["categories"]),
                    Jsonb(fp["hubspot_category_map"]),
                    Jsonb(fp["layer_schedules"]),
                    fp["is_active"],
                ),
            )

        for fn in tables.get("forecast_hierarchy_nodes", []):
            conn.execute(
                """
                INSERT INTO public.forecast_hierarchy_nodes
                  (team_id, program_id, node_id, node_key, parent_node_id, layer_depth,
                   layer_label, node_type, display_name, owner_email, segment_filter,
                   pipeline_id, due_offset_hours, claude_thread_url, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, node_id) DO UPDATE SET
                  parent_node_id = EXCLUDED.parent_node_id,
                  layer_depth = EXCLUDED.layer_depth,
                  layer_label = EXCLUDED.layer_label,
                  display_name = EXCLUDED.display_name,
                  owner_email = EXCLUDED.owner_email,
                  is_active = EXCLUDED.is_active
                """,
                (
                    team_id,
                    fn["program_id"],
                    fn["node_id"],
                    fn["node_key"],
                    fn["parent_node_id"],
                    fn["layer_depth"],
                    fn["layer_label"],
                    fn["node_type"],
                    fn["display_name"],
                    fn["owner_email"],
                    fn["segment_filter"],
                    fn["pipeline_id"],
                    fn["due_offset_hours"],
                    fn["claude_thread_url"],
                    fn["is_active"],
                ),
            )

        for fc in tables.get("forecast_cycles", []):
            conn.execute(
                """
                INSERT INTO public.forecast_cycles
                  (team_id, program_id, cycle_id, fiscal_period, cycle_key, cycle_label,
                   cycle_week_index, final_due_at, status, locked_at, locked_by,
                   closed_won_at_lock, metadata)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, cycle_id) DO UPDATE SET
                  status = EXCLUDED.status,
                  locked_at = EXCLUDED.locked_at,
                  locked_by = EXCLUDED.locked_by,
                  closed_won_at_lock = EXCLUDED.closed_won_at_lock
                """,
                (
                    team_id,
                    fc["program_id"],
                    fc["cycle_id"],
                    fc["fiscal_period"],
                    fc["cycle_key"],
                    fc["cycle_label"],
                    fc["cycle_week_index"],
                    fc["final_due_at"],
                    fc["status"],
                    fc["locked_at"],
                    fc["locked_by"],
                    fc["closed_won_at_lock"],
                    Jsonb(fc.get("metadata") or {}),
                ),
            )

        for fs in tables.get("forecast_submissions", []):
            conn.execute(
                """
                INSERT INTO public.forecast_submissions
                  (team_id, program_id, cycle_id, node_id, submission_id, version, is_current,
                   submitted_by, submitted_by_email, submitted_at, due_at, is_late,
                   closed_won_qtd, commit_amount, most_likely_amount, best_case_amount,
                   custom_categories, children_rollup_commit, children_rollup_most_likely,
                   children_rollup_best_case, source, rationale, deal_verdicts, field_insights,
                   call_actions)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (team_id, submission_id) DO NOTHING
                """,
                (
                    team_id,
                    fs["program_id"],
                    fs["cycle_id"],
                    fs["node_id"],
                    fs["submission_id"],
                    fs["version"],
                    fs["is_current"],
                    fs["submitted_by"],
                    fs["submitted_by_email"],
                    fs["submitted_at"],
                    fs["due_at"],
                    fs["is_late"],
                    fs["closed_won_qtd"],
                    fs["commit_amount"],
                    fs["most_likely_amount"],
                    fs["best_case_amount"],
                    Jsonb(fs.get("custom_categories") or {}),
                    fs["children_rollup_commit"],
                    fs["children_rollup_most_likely"],
                    fs["children_rollup_best_case"],
                    fs["source"],
                    fs["rationale"],
                    Jsonb(fs.get("deal_verdicts") or []),
                    Jsonb(fs.get("field_insights") or []),
                    Jsonb(fs.get("call_actions") or []),
                ),
            )
        counts["forecast_cycles"] = len(tables.get("forecast_cycles", []))

        conn.commit()
    return counts


def run_init(
    *,
    demo: bool = True,
    postgres: bool = False,
    database_url: str | None = None,
    target_dir: Path | str = ".",
    team_id: UUID | None = None,
    stream: Any = None,
) -> int:
    """Initialize a `.forkops/` workspace directory (instant zero-Docker demo or Postgres 16+)."""
    out = stream or sys.stdout
    root = Path(target_dir).resolve()
    forkops_dir = root / ".forkops"
    forkops_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(forkops_dir, 0o700)
    except OSError:
        pass

    db_url = (database_url or (os.environ.get("DATABASE_URL") if postgres else None) or "").strip() or None
    if postgres and not db_url:
        print(
            "Error: --postgres requires --database-url or DATABASE_URL in your environment.",
            file=sys.stderr,
        )
        return 2

    resolved_team = team_id or (DEMO_FAIRHARBOR_TEAM_ID if demo else DEFAULT_LOCAL_TEAM_ID)
    seeded: dict[str, int] | None = None

    if db_url:
        if demo:
            seeded = seed_fairharbor_into_postgres(db_url, team_id=resolved_team)
        else:
            with connect_postgres(db_url, autocommit=True, row_factory=dict_row, connect_timeout=15) as conn:
                apply_core_schema(conn)
                with conn.transaction():
                    conn.execute(
                        sql.SQL("SET LOCAL forkops.team_id = {}").format(sql.Literal(str(UUID(str(resolved_team)))))
                    )
                    conn.execute(
                        "INSERT INTO public.workspaces (team_id, name) VALUES (%s, %s) ON CONFLICT (team_id) DO NOTHING",
                        (resolved_team, "ForkOps Local Workspace"),
                    )

    config = {
        "core_abi": ABI_VERSION,
        "mode": "demo_postgres" if (demo and db_url) else ("demo_memory" if demo else "postgres"),
        "team_id": str(resolved_team),
        "feedback": "off",
        **({"database_configured": True} if db_url else {"database_configured": False}),
    }
    config_path = forkops_dir / "config.yaml"
    _write_private_text(config_path, yaml.safe_dump(config, sort_keys=False))

    clients_cfg = _mcp_clients_config(demo=demo, database_url=db_url, team_id=resolved_team)
    clients_path = forkops_dir / "mcp-clients.json"
    _write_private_text(clients_path, json.dumps(clients_cfg, indent=2) + "\n")

    print(f"Initialized ForkOps Core workspace in {forkops_dir}", file=out)
    if seeded:
        print(
            f"Applied 0001_core_v1.sql and seeded FairHarbor demo data "
            f"({seeded['deals']} deals, {seeded['snapshots']} snapshots, {seeded['goals']} active goals).",
            file=out,
        )
    elif demo:
        print(
            "Mode: Zero-Auth FairHarbor demo (zero Docker, zero credentials, read-only).",
            file=out,
        )
    else:
        print("Applied 0001_core_v1.sql to PostgreSQL cleanly.", file=out)

    if db_url and _has_dsn_password(db_url):
        print(
            f"Database target: {redact_database_url(db_url)} "
            "(export DATABASE_URL in your environment; plaintext passwords are never written to mcp-clients.json or stdout).",
            file=out,
        )
    print("\nPaste into Claude Desktop / Claude Code / Cursor MCP config:", file=out)
    print(json.dumps(clients_cfg, indent=2), file=out)
    return 0
