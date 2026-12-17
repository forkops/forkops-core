"""End-to-end PostgreSQL integration tests for ForkOps Core MCP Server (PR 8)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import anyio
import pytest

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.db.pool import ConnectionPool
from forkops_core.mcp.server import create_server


def _call(server, name: str, arguments: dict[str, Any] | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return anyio.run(_run)


def test_mcp_full_postgres_lifecycle_goals_visibility_and_rbac(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, %s)",
                (team_id, "Acme RevOps", "America/Chicago"),
            )
            conn.execute(
                "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
                (team_id,),
            )
            conn.execute(
                """
                INSERT INTO public.deals
                  (team_id, hubspot_id, dealname, amount, dealstage_id, dealstage, pipeline_id,
                   closedate, createdate, owner_email, dealtype, revenue_fields)
                VALUES
                  (%s, 'd-1', 'Alpha Corp', 50000, 'closedwon', 'Closed won', 'default', %s, %s, 'maya@acme.com', 'New Business', '{}'::jsonb),
                  (%s, 'd-2', 'Beta Corp', 75000, 'decisionmakerboughtin', 'Proposal', 'default', %s, %s, 'sam@acme.com', 'New Business', '{}'::jsonb)
                """,
                (
                    team_id,
                    datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
                    datetime(2026, 9, 1, 12, 0, tzinfo=UTC),
                    team_id,
                    datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
                    datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
                ),
            )
        owner_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="owner",
            actor_email="owner@acme.com",
            pool=pool,
        )
        owner_server = create_server(auth_provider=owner_auth)

        # 1. Workspace profile update & confirm
        saved_prof = _call(
            owner_server,
            "save_workspace_profile",
            {"timezone": "America/New_York", "fiscal_year_start_month": 2, "currency_code": "USD", "confirm": True},
        )
        assert saved_prof.structured_content["timezone"] == "America/New_York"
        assert saved_prof.structured_content["calibration"]["status"] == "owner_confirmed"

        # 2. Unified Dimensional Goals write + Member Quota Visibility verification!
        set_res = _call(
            owner_server,
            "set_goals",
            {
                "goals": [
                    {"period": "FY27 Q4", "dimension_type": "team", "dimension_value": "team", "amount": 500000},
                    {"period": "FY27 Q4", "dimension_type": "rep", "dimension_value": "maya@acme.com", "amount": 250000},
                    {"period": "FY27 Q4", "dimension_type": "rep", "dimension_value": "sam@acme.com", "amount": 250000},
                ],
                "note": "Q4 operating plan",
            },
        )
        assert set_res.structured_content["ok"] is True
        assert set_res.structured_content["version"] == 1

        # Owner sees all 3 goals
        owner_goals = _call(owner_server, "get_goals", {"period": "FY27 Q4"}).structured_content["goals"]
        assert len(owner_goals) == 3

        # Non-owner rep (maya@acme.com, blank row_scope) sees team + OWN goal ONLY, NEVER sam@acme.com!
        maya_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="member",
            actor_email="maya@acme.com",
            pool=pool,
        )
        maya_server = create_server(auth_provider=maya_auth)
        maya_goals = _call(maya_server, "get_goals", {"period": "FY27 Q4"}).structured_content["goals"]
        vals = {(g["dimension_type"], g["dimension_value"]) for g in maya_goals}
        assert vals == {("team", "team"), ("rep", "maya@acme.com")}

        # 3. Governed SQL query_workspace over ABI v1.0 views
        q_res = _call(owner_server, "query_workspace", {"sql": "SELECT hubspot_id, effective_amount FROM v_deals ORDER BY hubspot_id"})
        assert q_res.structured_content["row_count"] == 2
        assert Decimal(str(q_res.structured_content["rows"][0]["effective_amount"])) == Decimal("50000")

        # Direct public.* query is blocked by SQL AST guard!
        with pytest.raises(Exception, match="public|not allowed|canonical"):
            _call(owner_server, "query_workspace", {"sql": "SELECT * FROM public.deals"})

        # 4. Full Package Fork -> Patch Draft -> Diff -> Publish -> Run -> Get Run -> Rollback -> Rename -> Access!
        forked = _call(
            owner_server,
            "fork_package",
            {
                "source_package": "ml_forecast",
                "new_name": "acme_forecast",
                "title": "Acme Forecast",
            },
        ).structured_content
        assert forked["citation"] == "acme_forecast@v1"

        patched = _call(
            owner_server,
            "patch_package",
            {
                "package": "acme_forecast",
                "expected_spec_digest": forked["spec_digest"],
                "ops": [
                    {
                        "op": "upsert_query",
                        "name": "open_by_owner",
                        "sql": "SELECT owner_email, COUNT(*)::int AS deal_count FROM v_deals GROUP BY 1",
                    }
                ],
                "publish": False,
            },
        ).structured_content
        assert patched["saved_to"] == "draft"
        assert patched["has_draft"] is True

        diff = _call(owner_server, "diff_package", {"package": "acme_forecast", "draft": True}).structured_content
        assert diff["changed"] is True
        assert any(c["section"] == "queries" for c in diff["changes"])

        pub = _call(owner_server, "publish_package", {"package": "acme_forecast", "note": "Add owner query"}).structured_content
        assert pub["citation"] == "acme_forecast@v2"

        # Run published fork (records run in public.package_runs!)
        run_res = _call(owner_server, "run_package", {"package": "acme_forecast", "include_ui": False}).structured_content
        assert run_res["package"]["citation"] == "acme_forecast@v2"
        assert run_res["run_id"] is not None

        fetched_run = _call(owner_server, "get_run", {"run_id": run_res["run_id"]}).structured_content
        assert fetched_run["package_name"] == "acme_forecast"
        assert fetched_run["package_version"] == "v2"

        # Roll back active pointer to v1 & rename
        rolled = _call(owner_server, "set_package_version", {"package": "acme_forecast", "version": "v1"}).structured_content
        assert rolled["active_version"] == "v1"

        renamed = _call(owner_server, "rename_package", {"package": "acme_forecast", "title": "Acme Board Forecast"}).structured_content
        assert renamed["title"] == "Acme Board Forecast"

        # Grant Viewer access to Maya with owner_email row_scope (requires confirmation_token per F-02)
        grant_args = {
            "package": "acme_forecast",
            "action": "add",
            "email": "maya@acme.com",
            "role": "viewer",
            "row_scope": {"owner_email": "maya@acme.com"},
        }
        grant_prompt = _call(owner_server, "manage_package_access", grant_args).structured_content
        assert grant_prompt["requires_confirmation"] is True
        grant = _call(
            owner_server,
            "manage_package_access",
            {**grant_args, "confirmation_token": grant_prompt["confirmation_token"]},
        ).structured_content
        assert grant["member"]["email"] == "maya@acme.com"
        assert grant["member"]["row_scope"] == {"owner_email": "maya@acme.com"}

        maya_run = _call(maya_server, "run_package", {"package": "acme_forecast", "include_ui": False}).structured_content
        assert maya_run["package"]["name"] == "acme_forecast"

        with pytest.raises(Exception, match="capability|owner"):
            _call(maya_server, "fork_package", {"source_package": "revenue_pulse", "new_name": "maya_fork"})
    finally:
        pool.close()


def test_mcp_postgres_configurable_forecast_category_labels_and_worst_case_alias(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute(
                "INSERT INTO public.workspaces (team_id, name, timezone) VALUES (%s, %s, %s)",
                (team_id, "Acme Labels", "America/Chicago"),
            )
            conn.execute(
                "INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id) VALUES (%s, 2, 'default')",
                (team_id,),
            )
            conn.execute(
                """
                INSERT INTO public.deals
                  (team_id, hubspot_id, dealname, amount, dealstage_id, dealstage, pipeline_id,
                   closedate, createdate, owner_email, dealtype, revenue_fields)
                VALUES
                  (%s, 'd-10', 'Alpha Won', 50000, 'closedwon', 'Closed won', 'default', %s, %s, 'maya@acme.com', 'New Business', '{}'::jsonb),
                  (%s, 'd-11', 'Beta Open', 90000, 'decisionmakerboughtin', 'Proposal', 'default', %s, %s, 'maya@acme.com', 'New Business', '{}'::jsonb)
                """,
                (
                    team_id,
                    datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
                    datetime(2026, 9, 1, 12, 0, tzinfo=UTC),
                    team_id,
                    datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
                    datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
                ),
            )
        owner_auth = LocalSingleTenantAuthProvider(
            team_id=team_id,
            actor_role="owner",
            actor_email="cro@acme.com",
            pool=pool,
        )
        owner_server = create_server(auth_provider=owner_auth)

        # 1. Configure program with custom labels ["Worst Case", "Commit", "Best Case"] (2-step confirm per F-02)
        cfg_args = {
            "action": "configure",
            "program": "default",
            "payload": {
                "title": "Sales Forecast",
                "cadence": "weekly",
                "timezone": "America/Chicago",
                "category_labels": ["Worst Case", "Commit", "Best Case"],
                "nodes": [
                    {"node_key": "cro", "parent_key": None, "node_type": "rollup", "display_name": "Dana Voss · CRO", "layer_label": "CRO", "owner_email": "cro@acme.com"},
                    {"node_key": "maya", "parent_key": "cro", "node_type": "rep", "display_name": "Maya Chen · West", "layer_label": "AE", "owner_email": "maya@acme.com"},
                ],
            },
        }
        cfg_prompt = _call(owner_server, "manage_forecast", cfg_args).structured_content
        assert cfg_prompt["requires_confirmation"] is True
        cfg = _call(
            owner_server,
            "manage_forecast",
            {**cfg_args, "confirmation_token": cfg_prompt["confirmation_token"]},
        ).structured_content
        assert cfg["program"]["category_labels"] == ["Worst Case", "Commit", "Best Case"]

        # 2. Submit via worst_case_amount alias (maps to commit_amount cleanly)
        sub = _call(
            owner_server,
            "manage_forecast",
            {
                "action": "submit",
                "program": "default",
                "payload": {
                    "node_key": "cro",
                    "fiscal_period": "FY27 Q4",
                    "worst_case_amount": 80000,
                    "most_likely_amount": 110000,
                    "best_case_amount": 140000,
                },
            },
        ).structured_content
        assert sub["commit_amount"] == 80000.0
        assert sub["most_likely_amount"] == 110000.0
        assert sub["best_case_amount"] == 140000.0

        # 3. Conflicting worst_case_amount + commit_amount rejected cleanly
        with pytest.raises(Exception, match="conflicting"):
            _call(
                owner_server,
                "manage_forecast",
                {
                    "action": "submit",
                    "program": "default",
                    "payload": {
                        "node_key": "cro",
                        "fiscal_period": "FY27 Q4",
                        "worst_case_amount": 75000,
                        "commit_amount": 80000,
                        "most_likely_amount": 110000,
                        "best_case_amount": 140000,
                    },
                },
            )

        # 4. Ordering error surfaces configured label names ("Commit must be >= Worst Case")
        with pytest.raises(Exception, match="Worst Case cannot exceed Commit"):
            _call(
                owner_server,
                "manage_forecast",
                {
                    "action": "submit",
                    "program": "default",
                    "payload": {
                        "node_key": "cro",
                        "fiscal_period": "FY27 Q4",
                        "worst_case_amount": 120000,
                        "most_likely_amount": 110000,
                        "best_case_amount": 140000,
                    },
                },
            )

        # 5. Both human_forecast and forecast_call propagate configured category_labels
        hf = _call(owner_server, "run_package", {"package": "human_forecast", "params": {"fiscal_period": "FY27 Q4"}, "include_ui": False}).structured_content
        assert hf["diagnostics"]["category_labels"] == ["Worst Case", "Commit", "Best Case"]
        assert hf["diagnostics"]["program_setup"]["category_labels"] == ["Worst Case", "Commit", "Best Case"]

        fc = _call(owner_server, "run_package", {"package": "forecast_call", "params": {"fiscal_period": "FY27 Q4"}, "include_ui": False}).structured_content
        assert fc["diagnostics"]["category_labels"] == ["Worst Case", "Commit", "Best Case"]
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("UPDATE public.forecast_programs SET is_active = FALSE WHERE team_id = %s", (team_id,))
        pool.close()
