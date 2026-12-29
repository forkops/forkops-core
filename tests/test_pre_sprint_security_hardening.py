"""Pre-sprint security, ABI v1.0, goals, sync, cadence, pool, logging & 401 hardening tests (Track A)."""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import anyio
import httpx
import pytest

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.connectors.hubspot.client import ReadOnlyHubSpot
from forkops_core.connectors.sync.engine import SyncEngine
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.db.sql_query import (
    CANONICAL_VIEW_COLUMNS,
    QuerySpec,
    SQLExecutionError,
    SQLValidationError,
    _suggest_view_columns,
    execute_queries,
    execute_query,
    validate_sql,
)
from forkops_core.db.store import Store
from forkops_core.goals.service import capture_snapshot_goals, compute_goal_changes, record_goal_version
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
from forkops_core.mcp.server import create_server
from forkops_core.mcp.workspace_inspect import inspect_workspace
from forkops_core.notifications.cadence import (
    resolve_email_adapter,
    run_forecast_cadence_pass,
)
from forkops_core.notifications.resend import ResendAdapter
from forkops_core.notifications.smtp import SmtpAdapter
from forkops_core.observability import db_tls
from forkops_core.observability.logging import _BelowWarningFilter, event
from forkops_core.packages.access import PackageAccessStore
from forkops_core.protocols.auth import ActorContext
from forkops_core.protocols.connector import ConnectorCapabilities, PortalProfileSeed, SyncBatch
from forkops_core.protocols.goals import GoalRow
from forkops_core.protocols.notifications import DeliveryResult, NotificationDraft


def _call(server, name: str, arguments: dict[str, Any] | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return anyio.run(_run)


# =============================================================================
# P0-1 & P1-3: SQL AST Strict Function Allowlist, Composite Block & Column Hints
# =============================================================================


def test_p0_1_sql_ast_strict_allowlist_blocks_spi_and_unvetted_functions():
    blocked = [
        # Direct SPI arbitrary-SQL executors (P0-1 cross-tenant takeover vectors)
        "SELECT ts_stat('SELECT to_tsvector(rolname) FROM pg_catalog.pg_roles')",
        "SELECT ts_rewrite(to_tsquery('a'), 'SELECT to_tsquery(''a''), to_tsquery(''b'')')",
        # System / catalog / upgrade / info leak functions
        "SELECT ts_debug('english', 'test')",
        "SELECT ts_parse('default', 'test')",
        "SELECT ts_lexize('english_stem', 'running')",
        "SELECT ts_token_type('default')",
        "SELECT get_current_ts_config()",
        "SELECT getpgusername()",
        "SELECT currtid2('public.deals', '(0,1)')",
        "SELECT binary_upgrade_create_empty_extension('x', 'y', false, '1', NULL, NULL, NULL)",
        "SELECT unicode_version()",
        "SELECT icu_unicode_version()",
        # Arbitrary extension / unallowlisted functions fail closed
        "SELECT crosstab('SELECT 1')",
        "SELECT arbitrary_unknown_fn(1)",
        # Composite 3-part col.func smuggling & unknown 3-part view attributes blocked
        "SELECT d.dealname.ts_stat FROM v_deals d",
        "SELECT d.dealname.lower FROM v_deals d",
        "SELECT forkops_query.v_deals.crosstab FROM forkops_query.v_deals",
        "SELECT forkops_query.v_deals.hubspot_id.* FROM forkops_query.v_deals",
        # 2-part row.forbidden_func blocked
        "SELECT d.ts_stat FROM v_deals d",
        "SELECT d.ts_rewrite FROM v_deals d",
        "SELECT d.getpgusername FROM v_deals d",
    ]
    for q in blocked:
        with pytest.raises(SQLValidationError, match="not allowed|allowlist|Disallowed|Three-part"):
            validate_sql(q)

    # Pure analytical / math / string / date / JSON / aggregate / window functions remain allowed
    allowed = [
        "SELECT COALESCE(owner_email, 'unassigned'), COUNT(*)::int, ROUND(SUM(effective_amount), 2) FROM v_deals GROUP BY 1",
        "SELECT DATE_TRUNC('month', closedate), EXTRACT(YEAR FROM closedate), ROW_NUMBER() OVER (ORDER BY effective_amount DESC) FROM v_deals",
        "SELECT LOWER(TRIM(dealname)), REGEXP_REPLACE(dealname, '[^a-z]', '', 'g'), JSONB_AGG(hubspot_id) FROM v_deals GROUP BY 1, 2",
        "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY effective_amount), TRIM_SCALE(amount) FROM v_deals GROUP BY 2",
        "SELECT forkops_query.v_deals.hubspot_id FROM forkops_query.v_deals LIMIT 5",
    ]
    for q in allowed:
        v = validate_sql(q)
        assert v.views == ("v_deals",)


def test_p0_1_and_p1_3_live_pg_spi_blocked_and_column_suggestions_work(pg_conn):
    # Verify CANONICAL_VIEW_COLUMNS matches abi_v1_snapshot.json 100%
    abi_path = Path(__file__).resolve().parent / "conformance" / "abi_v1_snapshot.json"
    abi = json.loads(abi_path.read_text(encoding="utf-8"))
    assert set(CANONICAL_VIEW_COLUMNS.keys()) == set(abi["views"].keys())
    for view_name, cols in abi["views"].items():
        assert list(CANONICAL_VIEW_COLUMNS[view_name]) == [c[0] for c in cols]

    # P1-3: _suggest_view_columns returns real column suggestions
    assert "amount" in _suggest_view_columns("amnt", ["v_deals"])
    assert "effective_amount" in _suggest_view_columns("effective_amnt", ["v_deals"])

    team_a, team_b = uuid4(), uuid4()
    for tid, name in ((team_a, "Team A"), (team_b, "Team B")):
        pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, %s)", (tid, name))
        pg_conn.execute("INSERT INTO public.workspace_semantic_profile (team_id) VALUES (%s)", (tid,))
    pg_conn.execute(
        "INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, owner_email) VALUES (%s, 'b1', 'SECRET', 999999, 'ceo@b.example')",
        (team_b,),
    )

    viewer_a = Reader(
        pg_conn,
        team_a,
        actor_role="viewer",
        actor_email="a@a.example",
        row_scope={"owner_email": "a@a.example"},
    )
    # Single-query and batch SPI takeover payloads rejected before reaching Postgres
    with pytest.raises(SQLValidationError):
        execute_query(
            viewer_a,
            f"SELECT ts_stat('SELECT to_tsvector(pg_catalog.set_config(''forkops.team_id'', ''{team_b}'', true))')",
        )
    with pytest.raises(SQLValidationError):
        execute_queries(
            viewer_a,
            [
                QuerySpec(
                    name="pwn",
                    sql=f"SELECT ts_stat('SELECT to_tsvector(pg_catalog.set_config(''forkops.team_id'', ''{team_b}'', true))')",
                ),
                QuerySpec(name="steal", sql="SELECT hubspot_id FROM v_deals"),
            ],
        )

    # Live PG undefined-column diagnostic includes "Did you mean ...?"
    with pytest.raises(SQLExecutionError) as exc_info:
        execute_query(viewer_a, "SELECT amnt FROM v_deals", require_read_only=False)
    assert "Did you mean" in str(exc_info.value)
    assert "'amount'" in str(exc_info.value)


# =============================================================================
# P0-2, P0-3 & P1-2(SQL): ABI View Scoping & Quota/Forecast Isolation (Live PG)
# =============================================================================


def test_p0_2_p0_3_p1_2_abi_views_isolation_and_pipeline_default(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Scope Co')", (team_id,))
    pg_conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (team_id, revenue_field)
        VALUES (%s, 'custom_fields.arr_amount')
        """,
        (team_id,),
    )
    pg_conn.execute(
        """
        INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, pipeline_id, owner_email, segment, revenue_fields)
        VALUES
          (%s, 'd1', 'Default Pipe Deal', 10000, NULL, 'alice@co.test', 'smb', '{"arr_amount":"25000"}'::jsonb),
          (%s, 'd2', 'Ent Deal', 80000, 'ent_pipe', 'ent@co.test', 'enterprise', '{"arr_amount":"80000"}'::jsonb)
        """,
        (team_id, team_id),
    )
    # HubSpot native forecasts for alice & bob
    pg_conn.execute(
        """
        INSERT INTO public.forecasts (team_id, hubspot_id, owner_email, pipeline_id, forecast_type, amount)
        VALUES
          (%s, 'f1', 'alice@co.test', 'default', 'commit', 111111),
          (%s, 'f2', 'bob@co.test', 'default', 'commit', 222222)
        """,
        (team_id, team_id),
    )
    # Unified goals: workspace-wide (pipeline_id=NULL) + ent_pipe goal
    record_goal_version(
        pg_conn,
        team_id,
        (
            GoalRow(period="FY27 Q1", dimension_type="team", dimension_value="team", amount=Decimal("500000"), pipeline_id=None),
            GoalRow(period="FY27 Q1", dimension_type="team", dimension_value="team", amount=Decimal("300000"), pipeline_id="ent_pipe"),
        ),
        actor_email="owner@co.test",
    )

    # Forecast program with NULL pipeline_id, company rollup (NULL segment_filter), and enterprise node
    prog_id = uuid4()
    node_root, node_alice, node_ent = uuid4(), uuid4(), uuid4()
    cyc_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.forecast_programs (team_id, program_id, slug, title, pipeline_id) VALUES (%s, %s, 'default', 'Sales Forecast', NULL)",
        (team_id, prog_id),
    )
    pg_conn.execute(
        """
        INSERT INTO public.forecast_hierarchy_nodes
          (team_id, program_id, node_id, parent_node_id, node_key, layer_depth, node_type, display_name, owner_email, segment_filter, pipeline_id)
        VALUES
          (%s, %s, %s, NULL, 'company', 0, 'rollup', 'Company Rollup', 'cro@co.test', NULL, NULL),
          (%s, %s, %s, %s, 'alice', 1, 'rep', 'Alice', 'alice@co.test', 'smb', NULL),
          (%s, %s, %s, %s, 'ent', 1, 'rep', 'Ent Rep', 'ent@co.test', 'enterprise', 'ent_pipe')
        """,
        (team_id, prog_id, node_root, team_id, prog_id, node_alice, node_root, team_id, prog_id, node_ent, node_root),
    )
    pg_conn.execute(
        """
        INSERT INTO public.forecast_cycles (team_id, program_id, cycle_id, fiscal_period, cycle_key, cycle_label, final_due_at, closed_won_at_lock)
        VALUES (%s, %s, %s, 'FY27 Q1', 'w1', 'Week 1', now(), 777777)
        """,
        (team_id, prog_id, cyc_id),
    )
    for nid, rationale in ((node_root, "EXEC CONFIDENTIAL"), (node_alice, "ALICE CALL"), (node_ent, "ENT CALL")):
        pg_conn.execute(
            """
            INSERT INTO public.forecast_submissions (team_id, program_id, cycle_id, node_id, due_at, commit_amount, most_likely_amount, rationale)
            VALUES (%s, %s, %s, %s, now(), 100000, 120000, %s)
            """,
            (team_id, prog_id, cyc_id, nid, rationale),
        )
    for idx, (nid, nk, rec) in enumerate(
        ((node_root, "company", "cro@co.test"), (node_alice, "alice", "alice@co.test"), (node_ent, "ent", "ent@co.test")),
        start=1,
    ):
        pg_conn.execute(
            """
            INSERT INTO public.forecast_notifications_ledger
              (team_id, program_id, cycle_id, node_id, idempotency_key, node_key, recipient_email, notification_kind, checkin_url)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'due_soon', 'https://claude.ai/chat/12345678')
            """,
            (team_id, prog_id, cyc_id, nid, f"k{idx}", nk, rec),
        )

    owner_reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@co.test")
    # Use a distinct viewer email ('board@co.test', NOT node owner) to verify segment-only viewers still see matching segment nodes!
    seg_viewer = Reader(pg_conn, team_id, actor_role="viewer", actor_email="board@co.test", row_scope={"segment": "enterprise"})
    pipe_viewer = Reader(pg_conn, team_id, actor_role="viewer", actor_email="ent@co.test", row_scope={"pipeline_id": "ent_pipe"})
    blank_member = Reader(pg_conn, team_id, actor_role="member", actor_email="alice@co.test", row_scope={})
    anon_viewer = Reader(pg_conn, team_id, actor_role="viewer", actor_email=None, row_scope={})

    # P1-2: v_deals revenue_fields fallback for custom_fields.*
    d_rows = execute_query(owner_reader, "SELECT hubspot_id, effective_amount FROM v_deals ORDER BY hubspot_id", require_read_only=False).rows
    assert d_rows[0]["effective_amount"] == 25000.0

    # P0-2a: Segment-scoped viewer NEVER sees NULL-segment company rollup in hierarchy/submissions/notifications
    assert [r["node_key"] for r in execute_query(seg_viewer, "SELECT node_key FROM v_forecast_hierarchy", require_read_only=False).rows] == ["ent"]
    assert [r["node_key"] for r in execute_query(seg_viewer, "SELECT node_key FROM v_forecast_submissions", require_read_only=False).rows] == ["ent"]
    assert [r["node_key"] for r in execute_query(seg_viewer, "SELECT node_key FROM v_forecast_notifications", require_read_only=False).rows] == ["ent"]

    # P0-2b: Pipeline-scoped viewer ('ent_pipe') NEVER sees NULL-pipeline company notifications
    assert [r["node_key"] for r in execute_query(pipe_viewer, "SELECT node_key FROM v_forecast_notifications", require_read_only=False).rows] == ["ent"]

    # P0-2c: Blank-scope non-owner member (alice) sees ONLY her own subtree (never company/cro or ent)
    assert [r["node_key"] for r in execute_query(blank_member, "SELECT node_key FROM v_forecast_hierarchy", require_read_only=False).rows] == ["alice"]
    assert [r["node_key"] for r in execute_query(blank_member, "SELECT node_key FROM v_forecast_submissions", require_read_only=False).rows] == ["alice"]
    assert [r["node_key"] for r in execute_query(blank_member, "SELECT node_key FROM v_forecast_notifications", require_read_only=False).rows] == ["alice"]

    # Blank-scope viewer with no email fails closed -> 0 rows
    assert execute_query(anon_viewer, "SELECT node_key FROM v_forecast_hierarchy", require_read_only=False).row_count == 0
    assert execute_query(anon_viewer, "SELECT node_key FROM v_forecast_submissions", require_read_only=False).row_count == 0
    assert execute_query(anon_viewer, "SELECT node_key FROM v_forecast_notifications", require_read_only=False).row_count == 0

    # Owner still sees all 3 nodes/submissions/notifications
    assert execute_query(owner_reader, "SELECT node_key FROM v_forecast_hierarchy", require_read_only=False).row_count == 3
    assert execute_query(owner_reader, "SELECT node_key FROM v_forecast_submissions", require_read_only=False).row_count == 3
    assert execute_query(owner_reader, "SELECT node_key FROM v_forecast_notifications", require_read_only=False).row_count == 3

    # P0-3: v_forecasts enforces Member Forecast Privacy + scope_segment fail-closed
    assert execute_query(seg_viewer, "SELECT * FROM v_forecasts", require_read_only=False).row_count == 0
    member_fc = execute_query(blank_member, "SELECT owner_email, amount FROM v_forecasts", require_read_only=False).rows
    assert member_fc == [{"owner_email": "alice@co.test", "amount": 111111.0}]
    assert execute_query(anon_viewer, "SELECT * FROM v_forecasts", require_read_only=False).row_count == 0
    assert execute_query(owner_reader, "SELECT * FROM v_forecasts", require_read_only=False).row_count == 2

    # P1-2: v_goals coalesces NULL pipeline_id -> 'default' matching v_deals
    def_goals = execute_query(owner_reader, "SELECT amount FROM v_goals", row_scope={"pipeline_id": "default"}, require_read_only=False).rows
    assert def_goals == [{"amount": 500000.0}]
    ent_goals = execute_query(owner_reader, "SELECT amount FROM v_goals", row_scope={"pipeline_id": "ent_pipe"}, require_read_only=False).rows
    assert ent_goals == [{"amount": 300000.0}]

    # P1-2: v_forecast_cycles masks closed_won_at_lock for owner/segment scoped viewers, keeps for owner
    assert execute_query(owner_reader, "SELECT closed_won_at_lock FROM v_forecast_cycles", require_read_only=False).rows[0]["closed_won_at_lock"] == 777777.0
    assert execute_query(seg_viewer, "SELECT closed_won_at_lock FROM v_forecast_cycles", require_read_only=False).rows[0]["closed_won_at_lock"] is None


# =============================================================================
# P0-4, P0-5, P1-2(set_goals), P1-7(manage_forecast), P1-10(local/access)
# =============================================================================


def test_p0_4_p0_5_p1_2_p1_7_p1_10_mcp_scoping_and_auth_hardening(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Hardening Co')", (team_id,))
            conn.execute("INSERT INTO public.workspace_semantic_profile (team_id) VALUES (%s)", (team_id,))
            conn.execute(
                """
                INSERT INTO public.deals (team_id, hubspot_id, dealname, amount, dealstage, pipeline_id, owner_email, segment)
                VALUES
                  (%s, 'd1', 'Maya Deal', 50000, 'Open', 'default', 'maya@co.test', 'smb'),
                  (%s, 'd2', 'Sam Secret Deal', 250000, 'Open', 'default', 'sam@co.test', 'enterprise')
                """,
                (team_id, team_id),
            )
            record_goal_version(
                conn,
                team_id,
                (
                    GoalRow(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("600000")),
                    GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="maya@co.test", amount=Decimal("250000")),
                    GoalRow(period="FY27 Q4", dimension_type="rep", dimension_value="sam@co.test", amount=Decimal("350000")),
                ),
                actor_email="owner@co.test",
            )
            access = PackageAccessStore(conn, team_id)
            access.grant_member(
                package_name="private_fork",
                email="maya@co.test",
                role="viewer",
                row_scope={"owner_email": "maya@co.test"},
                granted_by="owner@co.test",
            )
            access.grant_member(
                package_name="revoked_fork",
                email="maya@co.test",
                role="viewer",
                row_scope={"owner_email": "maya@co.test"},
                granted_by="owner@co.test",
            )
            access.revoke_member(package_name="revoked_fork", email="maya@co.test")

        owner_auth = LocalSingleTenantAuthProvider(team_id=team_id, actor_role="owner", actor_email="owner@co.test", pool=pool)
        maya_viewer_auth = LocalSingleTenantAuthProvider(team_id=team_id, actor_role="viewer", actor_email="maya@co.test", pool=pool)
        maya_member_auth = LocalSingleTenantAuthProvider(team_id=team_id, actor_role="member", actor_email="maya@co.test", pool=pool)

        owner_server = create_server(auth_provider=owner_auth)
        viewer_server = create_server(auth_provider=maya_viewer_auth)
        member_server = create_server(auth_provider=maya_member_auth)

        # P0-5: query_workspace gated behind "draft" -> blocked for Viewer & Member, allowed for Owner
        with pytest.raises(Exception, match="capability|draft|owner"):
            _call(viewer_server, "query_workspace", {"sql": "SELECT * FROM v_deals"})
        with pytest.raises(Exception, match="capability|draft|owner"):
            _call(member_server, "query_workspace", {"sql": "SELECT * FROM v_deals"})
        assert _call(owner_server, "query_workspace", {"sql": "SELECT COUNT(*)::int AS n FROM v_deals"}).structured_content["rows"] == [{"n": 2}]

        # P0-4: inspect_workspace(include_samples=True) on Cloud-style blank-scope Viewer inherits package_members row_scope!
        v_insp = _call(viewer_server, "inspect_workspace", {"include_samples": True}).structured_content
        assert v_insp["counts"]["deals"] == 1
        assert v_insp["counts"]["active_goals"] == 1
        assert [d["hubspot_id"] for d in v_insp["sample_deals"]] == ["d1"]

        # P0-5: get_goals for Viewer inherits package_members row_scope (only Maya's quota, zero Sam)
        v_goals = _call(viewer_server, "get_goals").structured_content["goals"]
        assert [(g["dimension_type"], g["dimension_value"]) for g in v_goals] == [("rep", "maya@co.test")]

        # P0-4 & P0-5: If Viewer has conflicting row_scopes across 2 packages, BOTH inspect_workspace
        # AND get_goals fail closed (never widening get_goals to {} / workspace-wide team quota!)
        with pool.transaction(read_only=False) as conn:
            PackageAccessStore(conn, team_id).grant_member(
                package_name="second_fork",
                email="maya@co.test",
                role="viewer",
                row_scope={"segment": "enterprise"},
                granted_by="owner@co.test",
            )
        with pytest.raises(Exception, match="distinct package row scopes|Access"):
            _call(viewer_server, "inspect_workspace", {"include_samples": True})
        with pytest.raises(Exception, match="distinct package row scopes|Access"):
            _call(viewer_server, "get_goals")

        # P0-5: Revoked / zero-active-grant Viewer ALSO fails closed on get_goals & inspect_workspace!
        revoked_viewer_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="viewer",
            actor_email="revoked@co.test",
            pool=pool,
        )
        revoked_viewer_server = create_server(auth_provider=revoked_viewer_auth)
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call(revoked_viewer_server, "get_goals")
        with pytest.raises(Exception, match="no active package grants|Access"):
            _call(revoked_viewer_server, "inspect_workspace")

        # Genuinely active blank-scope Viewer grant: allowed on get_goals (Member Quota Visibility:
        # team + own rep only, never Sam), still fails closed on inspect_workspace!
        with pool.transaction(read_only=False) as conn:
            PackageAccessStore(conn, team_id).grant_member(
                package_name="sales_analytics",
                email="exec_viewer@co.test",
                role="viewer",
                row_scope={},
                granted_by="owner@co.test",
            )
        exec_viewer_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="viewer",
            actor_email="exec_viewer@co.test",
            pool=pool,
        )
        exec_viewer_server = create_server(auth_provider=exec_viewer_auth)
        exec_goals = _call(exec_viewer_server, "get_goals").structured_content["goals"]
        assert [(g["dimension_type"], g["dimension_value"]) for g in exec_goals] == [("team", "team")]
        with pytest.raises(Exception, match="explicit row_scope|owner role|Access"):
            _call(exec_viewer_server, "inspect_workspace")

        # user_id-keyed package_members lookup (when actor_email changed or is None):
        # resolve_workspace_scope, LocalSingleTenantAuthProvider, and PackageAccessStore all match user_id!
        uid_viewer = uuid4()
        with pool.transaction(read_only=False) as conn:
            access_uid = PackageAccessStore(conn, team_id)
            access_uid.grant_member(
                package_name="uid_fork",
                email="old-maya@co.test",
                role="viewer",
                row_scope={"owner_email": "maya@co.test"},
                granted_by="owner@co.test",
                user_id=uid_viewer,
            )
            access_uid.grant_member(
                package_name="uid_revoked_fork",
                email="old-maya@co.test",
                role="viewer",
                row_scope={"owner_email": "maya@co.test"},
                granted_by="owner@co.test",
                user_id=uid_viewer,
            )
            access_uid.revoke_member(package_name="uid_revoked_fork", email="old-maya@co.test")

        uid_viewer_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="viewer",
            actor_email="renamed-maya@co.test",
            actor_user_id=uid_viewer,
            pool=pool,
        )
        uid_viewer_server = create_server(auth_provider=uid_viewer_auth)
        uid_insp = _call(uid_viewer_server, "inspect_workspace", {"include_samples": True}).structured_content
        assert uid_insp["counts"]["deals"] == 1
        assert [d["hubspot_id"] for d in uid_insp["sample_deals"]] == ["d1"]
        uid_goals = _call(uid_viewer_server, "get_goals").structured_content["goals"]
        assert [(g["dimension_type"], g["dimension_value"]) for g in uid_goals] == [("rep", "maya@co.test")]

        with owner_auth.open_reader(owner_auth.resolve_actor()) as rdr:
            uid_actor = ActorContext(
                team_id=team_id,
                actor_role="viewer",
                actor_email=None,
                actor_user_id=uid_viewer,
                row_scope={"owner_email": "sam@co.test"},
            )
            dec_uid_ok = uid_viewer_auth.check_package_access(rdr, uid_actor, "uid_fork")
            assert dec_uid_ok.allowed is True
            assert dec_uid_ok.effective_row_scope["owner_email"] == "maya@co.test"
            dec_uid_rev = uid_viewer_auth.check_package_access(rdr, uid_actor, "uid_revoked_fork")
            assert dec_uid_rev.allowed is False
            assert "revoked" in (dec_uid_rev.reason or "").lower()
            store_acc = PackageAccessStore(rdr.conn, team_id)
            assert store_acc.can_view_package(package_name="uid_fork", actor=uid_actor) is True
            assert store_acc.get_effective_row_scope(package_name="uid_fork", actor=uid_actor)["owner_email"] == "maya@co.test"

        # P1-2: set_goals catches invalid Decimal strings cleanly (no internal ConversionSyntax leak)
        with pytest.raises(Exception) as bad_goal_exc:
            _call(
                owner_server,
                "set_goals",
                {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": "not_a_number"}]},
            )
        assert "ForkOps internal error" not in str(bad_goal_exc.value)
        assert "Invalid decimal" in str(bad_goal_exc.value)

        # P1-10: LocalSingleTenantAuthProvider fails closed on revoked & non-member private forks,
        # and DB grant_scope dominates caller-supplied row_scope
        with owner_auth.open_reader(owner_auth.resolve_actor()) as rdr:
            maya_spoofed = ActorContext(
                team_id=team_id,
                actor_role="viewer",
                actor_email="maya@co.test",
                row_scope={"owner_email": "sam@co.test"},
            )
            dec_ok = maya_viewer_auth.check_package_access(rdr, maya_spoofed, "private_fork")
            assert dec_ok.allowed is True
            assert dec_ok.effective_row_scope["owner_email"] == "maya@co.test"

            dec_revoked = maya_viewer_auth.check_package_access(rdr, maya_spoofed, "revoked_fork")
            assert dec_revoked.allowed is False
            assert "revoked" in (dec_revoked.reason or "").lower()

            dec_ungranted = maya_viewer_auth.check_package_access(rdr, maya_spoofed, "ungranted_private_fork")
            assert dec_ungranted.allowed is False

            # PackageAccessStore.get_effective_row_scope also lets grant_scope dominate caller scope
            eff = PackageAccessStore(rdr.conn, team_id).get_effective_row_scope(
                package_name="private_fork",
                actor=maya_spoofed,
            )
            assert eff["owner_email"] == "maya@co.test"

        # P1-7: manage_forecast allows non-owner member ("run") to call submit/link_thread,
        # blocks viewer, and blocks member on admin actions (configure/lock/nudge)
        with pytest.raises(Exception, match="Viewers cannot submit"):
            _call(viewer_server, "manage_forecast", {"action": "submit", "payload": {"node_key": "maya"}})
        with pytest.raises(Exception, match="capability"):
            _call(member_server, "manage_forecast", {"action": "lock"})
        # Member reaches forecast_service cleanly (fails on unconfigured program, NOT capability denial!)
        with pytest.raises(Exception, match="configure"):
            _call(member_server, "manage_forecast", {"action": "submit", "payload": {"node_key": "maya"}})
    finally:
        pool.close()


def test_p0_4_demo_memory_inspect_workspace_honors_row_scope():
    base_actor = DemoMemoryAuthProvider().resolve_actor()
    scoped_actor = ActorContext(
        team_id=base_actor.team_id,
        actor_role="viewer",
        actor_email="maya@fairharbor.example",
        scopes=("packages:run",),
        row_scope={"owner_email": "maya@fairharbor.example"},
        is_demo=True,
    )
    reader = DemoMemoryReader(scoped_actor)
    insp = inspect_workspace(reader, include_samples=True)
    assert insp["counts"]["deals"] >= 1
    assert all(d["owner_email"] == "maya@fairharbor.example" for d in insp["sample_deals"])


# =============================================================================
# P1-2: Tier-2 HubSpot Snapshot Goals + Dynamic FY Start & Line Items / Quotes Sync
# =============================================================================


def test_p1_2_capture_snapshot_goals_includes_tier2_hubspot_and_sync_uses_profile_fy(pg_conn):
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="FY4 Co", timezone="UTC")
    # Non-default fiscal year start month = 4 (April)
    pg_conn.execute(
        "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month) VALUES (%s, 4)",
        (team_id,),
    )
    now = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)

    class StubConnector:
        connector_id = "hubspot"
        capabilities = ConnectorCapabilities(
            supported_objects=frozenset({"deals", "companies", "products", "line_items", "quotes", "forecasts", "goals"}),
            supports_property_history=False,
            supports_native_goals=True,
        )

        def profile_portal(self):
            return PortalProfileSeed(portal_id="123", timezone="UTC", currency_code="USD", default_pipeline_id="default")

        def fetch_pipelines_and_stages(self):
            return ({"id": "default", "label": "Sales", "stages": [{"id": "open", "label": "Open", "displayOrder": 1}]},)

        def fetch_owners(self):
            return ({"id": "1", "email": "maya@fy4.example", "firstName": "Maya", "lastName": "Chen"},)

        def fetch_native_goals(self):
            # April 15 with fy_start_month=4 is FY27 Q1 (with hardcoded fy=2 it would have been FY27 Q1 too;
            # use Feb 15: with fy=4 it is FY26 Q4, whereas with hardcoded fy=2 it would be FY27 Q1!)
            return (
                {
                    "id": "hs_goal_1",
                    "properties": {
                        "hs_goal_name": "Q4 Maya",
                        "hubspot_owner_id": "1",
                        "hs_kpi_object_type_id": "0-3",
                        "hs_kpi_property_name": "amount",
                        "hs_kpi_metric_type": "SUM",
                        "hs_target_amount": "150000",
                        "hs_start_datetime": "2026-02-15T00:00:00Z",
                        "hs_end_datetime": "2026-03-31T23:59:59Z",
                    },
                },
            )

        def fetch_changes(self, *, object_type, cursor, since, extra_properties=()):
            if object_type == "deals":
                yield SyncBatch(
                    object_type="deals",
                    records=({"id": "d1", "properties": {"dealname": "D1", "amount": "50000", "dealstage": "open", "pipeline": "default", "hubspot_owner_id": "1"}},),
                    next_cursor="1000",
                    next_cursor_ts=now,
                    has_more=False,
                )
            elif object_type == "line_items":
                yield SyncBatch(
                    object_type="line_items",
                    records=({"id": "li1", "properties": {"name": "Seat", "quantity": "10", "price": "500", "amount": "5000"}, "associations": {"deals": {"results": [{"id": "d1"}]}}},),
                    next_cursor="1000",
                    next_cursor_ts=now,
                    has_more=False,
                )
            elif object_type == "quotes":
                yield SyncBatch(
                    object_type="quotes",
                    records=({"id": "qt1", "properties": {"hs_title": "Q1 Quote", "hs_status": "SIGNED", "hs_quote_amount": "50000", "hs_currency": "USD"}, "associations": {"deals": {"results": [{"id": "d1"}]}}},),
                    next_cursor="1000",
                    next_cursor_ts=now,
                    has_more=False,
                )
            else:
                return

        def fetch_history_wave(self, deal_ids, *, properties=()):
            return ()

        def fetch_all_ids_for_reconcile(self, object_type="deals"):
            return frozenset({"d1"})

    engine = SyncEngine(store, StubConnector(), now=lambda: now)
    summary = engine.run_sync(include_history=False, take_snapshot=True)
    assert summary.native_goals_upserted == 1
    assert summary.snapshot_id is not None

    # Goal period must be FY26 Q4 (fy_start_month=4), NOT FY27 Q1 (hardcoded fy=2)!
    goal_row = pg_conn.execute(
        "SELECT period, target_amount FROM public.hubspot_goal_targets WHERE team_id = %s", (team_id,)
    ).fetchone()
    assert goal_row["period"] == "FY26 Q4"

    # Line items and quotes were synced and are queryable through ABI views
    reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@fy4.example")
    assert execute_query(reader, "SELECT hubspot_id, deal_hubspot_id, amount FROM v_deal_line_items", require_read_only=False).rows == [
        {"hubspot_id": "li1", "deal_hubspot_id": "d1", "amount": 5000.0}
    ]
    assert execute_query(reader, "SELECT hubspot_id, deal_hubspot_id, title FROM v_quotes", require_read_only=False).rows == [
        {"hubspot_id": "qt1", "deal_hubspot_id": "d1", "title": "Q1 Quote"}
    ]

    # Tier-2 HubSpot goal was captured in snapshot_goal_rows without promoting to goal_active or polluting compute_goal_changes
    # Re-running capture_snapshot_goals on the same snapshot_id must be 100% idempotent (0 duplicate rows).
    assert capture_snapshot_goals(pg_conn, team_id, summary.snapshot_id) == 0
    snap_goals = pg_conn.execute(
        "SELECT period, dimension_type, dimension_value, amount, source FROM public.snapshot_goal_rows WHERE team_id = %s AND snapshot_id = %s",
        (team_id, summary.snapshot_id),
    ).fetchall()
    assert len(snap_goals) == 1
    assert snap_goals[0]["source"] == "hubspot"
    assert snap_goals[0]["period"] == "FY26 Q4"
    assert pg_conn.execute("SELECT COUNT(*) AS n FROM public.goal_active WHERE team_id = %s", (team_id,)).fetchone()["n"] == 0
    assert compute_goal_changes(pg_conn, team_id) == []

    # Re-calling capture_snapshot_goals on a second snapshot with Tier-1 override respects Tier-1 > Tier-2
    record_goal_version(
        pg_conn,
        team_id,
        (GoalRow(period="FY26 Q4", dimension_type="rep", dimension_value="maya@fy4.example", amount=Decimal("200000")),),
        actor_email="owner@fy4.example",
    )
    snap2 = pg_conn.execute(
        "INSERT INTO public.snapshots (team_id, taken_at, snapshot_date, label) VALUES (%s, %s, %s, 's2') RETURNING snapshot_id",
        (team_id, now, date(2026, 4, 15)),
    ).fetchone()["snapshot_id"]
    assert capture_snapshot_goals(pg_conn, team_id, snap2) == 1
    sg2 = pg_conn.execute(
        "SELECT amount, source FROM public.snapshot_goal_rows WHERE team_id = %s AND snapshot_id = %s",
        (team_id, snap2),
    ).fetchall()
    assert [(r["amount"], r["source"]) for r in sg2] == [(Decimal("200000"), "runtime")]


# =============================================================================
# P1-7: Cadence NotificationChannelAdapter Wiring (Resend + SMTP + Injected)
# =============================================================================


def test_p1_7_cadence_resolves_smtp_resend_and_injected_adapter(pg_conn):
    assert isinstance(
        resolve_email_adapter(environ={"FORKOPS_SMTP_HOST": "smtp.example.com", "FORKOPS_EMAIL_FROM": "alerts@forkops.example"}),
        SmtpAdapter,
    )
    assert isinstance(
        resolve_email_adapter(environ={"RESEND_API_KEY": "re_test", "FORKOPS_EMAIL_FROM": "alerts@forkops.example"}),
        ResendAdapter,
    )

    sent_drafts: list[NotificationDraft] = []

    class FakeAdapter:
        channel = "email"

        def is_configured(self) -> bool:
            return True

        def send(self, draft: NotificationDraft) -> DeliveryResult:
            sent_drafts.append(draft)
            return DeliveryResult(status="sent", provider_message_id="fake_msg_1")

    team_id, prog_id, node_id = uuid4(), uuid4(), uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Cadence Co')", (team_id,))
    pg_conn.execute(
        """
        INSERT INTO public.forecast_programs (team_id, program_id, slug, title, final_due_weekday, final_due_time_local, timezone)
        VALUES (%s, %s, 'default', 'Weekly Forecast', 2, '17:00', 'UTC')
        """,
        (team_id, prog_id),
    )
    pg_conn.execute(
        """
        INSERT INTO public.forecast_hierarchy_nodes
          (team_id, program_id, node_id, node_key, layer_depth, node_type, display_name, owner_email)
        VALUES (%s, %s, %s, 'rep1', 0, 'rep', 'Maya Chen', 'maya@cadence.example')
        """,
        (team_id, prog_id, node_id),
    )
    # Run right after Wednesday 17:00 UTC deadline so node is overdue and triggers dispatch
    res = run_forecast_cadence_pass(
        pg_conn,
        now=datetime(2026, 11, 18, 18, 0, tzinfo=UTC),
        adapter=FakeAdapter(),
    )
    assert res["sent"] == 1
    assert len(sent_drafts) == 1
    assert isinstance(sent_drafts[0], NotificationDraft)
    assert sent_drafts[0].recipient_address == "maya@cadence.example"


# =============================================================================
# P1-13 & P1-14: Pool Timeouts, TCP Keepalives, Structured Logging & 401 Force Refresh
# =============================================================================


def test_p1_13_pool_timeouts_idle_default_and_keepalives(pg_database_url: str, monkeypatch):
    pool = ConnectionPool(pg_database_url, max_size=2)
    try:
        assert pool.max_idle_seconds == 60.0
        assert pool.statement_timeout_ms == 30_000
        assert pool.idle_in_transaction_session_timeout_ms == 60_000
        with pool.transaction(read_only=True) as conn:
            st = conn.execute("SHOW statement_timeout").fetchone()["statement_timeout"]
            it = conn.execute("SHOW idle_in_transaction_session_timeout").fetchone()["idle_in_transaction_session_timeout"]
            assert st == "30s"
            assert it == "1min"
    finally:
        pool.close()

    # Verify connect_postgres injects TCP keepalives without mutating explicit overrides
    captured: dict[str, Any] = {}

    def fake_connect(conninfo, **kwargs):
        captured["conninfo"] = conninfo
        captured["kwargs"] = kwargs
        return "ok"

    monkeypatch.setattr(db_tls.psycopg, "connect", fake_connect)
    assert db_tls.connect_postgres("postgresql://u@127.0.0.1:5432/db") == "ok"
    assert captured["kwargs"]["keepalives"] == 1
    assert captured["kwargs"]["keepalives_idle"] == 30
    assert captured["kwargs"]["keepalives_interval"] == 10
    assert captured["kwargs"]["keepalives_count"] == 3


def test_p1_13_logging_level_stdout_routing_and_worker_fields():
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    logger = logging.getLogger(f"forkops_core.test_{uuid4().hex}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    out_h = logging.StreamHandler(out_buf)
    out_h.addFilter(_BelowWarningFilter())
    err_h = logging.StreamHandler(err_buf)
    err_h.setLevel(logging.WARNING)
    logger.addHandler(out_h)
    logger.addHandler(err_h)

    info_payload = event(
        logger,
        "fleet_tick_completed",
        ok=5,
        failed=0,
        probed=2,
        history_queued=1,
        channel="forkops_sync_wake",
        secret_leak="nope",
    )
    assert info_payload["level"] == "info"
    assert info_payload["ok"] == 5
    assert info_payload["probed"] == 2
    assert info_payload["history_queued"] == 1
    assert info_payload["channel"] == "forkops_sync_wake"
    assert "secret_leak" not in info_payload
    assert out_buf.getvalue().strip() != ""
    assert err_buf.getvalue() == ""

    err_payload = event(
        logger,
        "sync_failed",
        status="error",
        error_type="HubSpotRateLimited",
        backoff_seconds=300,
    )
    assert err_payload["level"] == "error"
    assert err_payload["error_type"] == "HubSpotRateLimited"
    assert err_payload["backoff_seconds"] == 300
    assert err_buf.getvalue().strip() != ""


def test_p1_14_hubspot_401_triggers_force_refresh_and_legacy_fallback():
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401, json={"message": "expired"})
        return httpx.Response(200, json={"results": []})

    class ForceAuth:
        auth_kind = "oauth"
        force_seen: bool | None = None

        def authorization_headers(self, team_id: UUID):
            return {"Authorization": "Bearer tok"}

        def portal_key(self, team_id: UUID):
            return "123"

        def refresh_if_needed(self, team_id: UUID, *, force: bool = False) -> bool:
            self.force_seen = force
            return True

    auth = ForceAuth()
    with ReadOnlyHubSpot(uuid4(), auth, transport=httpx.MockTransport(handler)) as hs:
        assert hs.pipelines() == []
    assert auth.force_seen is True
    assert calls["n"] == 2

    # Legacy 1-arg test double still works cleanly via TypeError fallback
    calls["n"] = 0

    class LegacyAuth:
        auth_kind = "oauth"
        refreshed = False

        def authorization_headers(self, team_id: UUID):
            return {"Authorization": "Bearer tok"}

        def portal_key(self, team_id: UUID):
            return "123"

        def refresh_if_needed(self, team_id: UUID) -> bool:
            self.refreshed = True
            return True

    legacy = LegacyAuth()
    with ReadOnlyHubSpot(uuid4(), legacy, transport=httpx.MockTransport(handler)) as hs:
        assert hs.pipelines() == []
    assert legacy.refreshed is True
    assert calls["n"] == 2
