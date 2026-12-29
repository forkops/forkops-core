"""PR 1 Security Remediation Tests: F-01, F-02, F-06, F-12, F-13, F-24, F-38, F-39."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import anyio
import pytest
from packages.sales_forecast.engine.human import compute_human_forecast
from starlette.testclient import TestClient

from forkops_core.auth.local import LocalSingleTenantAuthProvider, _clean_role
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import QueryError, Reader
from forkops_core.goals.service import GoalValidationError, normalize_goal_row, save_goals_slice
from forkops_core.mcp import __main__ as mcp_cli
from forkops_core.mcp import executor, forecast_service
from forkops_core.mcp.confirm import ConfirmationError, WriteConfirmationStore
from forkops_core.mcp.server import create_server
from forkops_core.mcp.transport import create_http_app
from forkops_core.packages.access import AccessDeniedError, require_attributed_actor, require_writable
from forkops_core.protocols.auth import ActorContext
from forkops_core.protocols.goals import GoalRow

STRONG_TOKEN = "f1e2d3c4b5a69788796a5b4c3d2e1f0a1122334455667788"


def _call(server, name: str, arguments: dict[str, Any] | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return anyio.run(_run)


def _list_tools(server):
    async def _run():
        return await server.list_tools()

    return anyio.run(_run)


# =============================================================================
# F-01: Local role fail-closed, least-privilege default, attributed writes
# =============================================================================


def test_f01_clean_role_rejects_typos_and_defaults_to_viewer():
    assert _clean_role(None) == "viewer"
    assert _clean_role("") == "viewer"
    assert _clean_role("   ") == "viewer"
    assert _clean_role("OWNER") == "owner"
    assert _clean_role("member") == "member"
    assert _clean_role("viewer") == "viewer"

    for bad in ("ownre", "admin", "superuser", "root", "editor", "owner "):
        if bad.strip() == "owner":
            continue
        with pytest.raises(ValueError, match="Unrecognized ForkOps actor role"):
            _clean_role(bad)

    # LocalSingleTenantAuthProvider defaults to least-privileged viewer when unset
    default_provider = LocalSingleTenantAuthProvider(env={})
    actor = default_provider.resolve_actor()
    assert actor.actor_role == "viewer"
    assert actor.scopes == ("packages:run",)

    # Supports FORKOPS_LOCAL_* primary env vars and rejects typos fail-closed
    local_provider = LocalSingleTenantAuthProvider(
        env={
            "FORKOPS_LOCAL_ROLE": "owner",
            "FORKOPS_LOCAL_EMAIL": "Admin@Corp.Test",
            "FORKOPS_LOCAL_SCOPE_SEGMENT": "Enterprise",
        }
    )
    local_actor = local_provider.resolve_actor()
    assert local_actor.actor_role == "owner"
    assert local_actor.actor_email == "admin@corp.test"
    assert local_actor.row_scope == {"segment": "enterprise"}

    with pytest.raises(ValueError, match="Unrecognized ForkOps actor role"):
        LocalSingleTenantAuthProvider(env={"FORKOPS_LOCAL_ROLE": "ownre"}).resolve_actor()
    with pytest.raises(ValueError, match="Unrecognized ForkOps actor role"):
        LocalSingleTenantAuthProvider(env={"FORKOPS_SIMULATE_ROLE": "superadmin"}).resolve_actor()
    with pytest.raises(ValueError, match="Unrecognized ForkOps actor role"):
        LocalSingleTenantAuthProvider(actor_role="ownre")  # type: ignore[arg-type]


def test_f01_unattributed_writes_are_refused():
    unattributed_owner = ActorContext(
        team_id=uuid4(),
        actor_role="owner",
        actor_email=None,
        actor_user_id=None,
        scopes=("mcp:tools",),
    )
    with pytest.raises(AccessDeniedError, match="attributed actor identity"):
        require_attributed_actor(unattributed_owner, action="set goals")
    with pytest.raises(AccessDeniedError, match="attributed actor identity"):
        require_writable(unattributed_owner, action="patch packages")

    # Even through MCP server tools, an unattributed owner cannot execute writes
    server = create_server(
        auth_provider=LocalSingleTenantAuthProvider(
            team_id=uuid4(),
            actor_role="owner",
            actor_email=None,
            actor_user_id=None,
            env={},
        )
    )
    for tool_name, args in (
        ("set_goals", {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 100}]}),
        ("manage_forecast", {"action": "submit", "payload": {"node_key": "rep1", "most_likely_amount": 100}}),
        ("patch_package", {"package": "sales_analytics", "ops": [{"op": "set_config", "config": {}}]}),
        ("manage_package_access", {"package": "sales_analytics", "action": "add", "email": "a@b.com"}),
    ):
        with pytest.raises(Exception, match="attributed actor identity"):
            _call(server, tool_name, args)


# =============================================================================
# F-02: Confirmation store, destructive hints, draft-only patch, dry_run nudge
# =============================================================================


def test_f02_write_confirmation_store_single_use_and_binding():
    now_t = {"t": 1000.0}
    store = WriteConfirmationStore(ttl_seconds=60.0, clock=lambda: now_t["t"])
    actor_a = ActorContext(team_id=uuid4(), actor_role="owner", actor_email="alice@co.test", scopes=("mcp:tools",))
    actor_b = ActorContext(team_id=actor_a.team_id, actor_role="owner", actor_email="bob@co.test", scopes=("mcp:tools",))

    issued = store.issue(
        actor_a,
        action="manage_forecast.lock",
        target="default",
        payload={"fiscal_period": "FY27 Q4"},
        summary="Lock FY27 Q4",
    )
    tok = issued["confirmation_token"]
    assert issued["requires_confirmation"] is True
    assert tok.startswith("fok_conf_")

    # Wrong actor rejected
    with pytest.raises(ConfirmationError, match="actor"):
        store.consume(actor_b, token=tok, action="manage_forecast.lock", target="default", payload={"fiscal_period": "FY27 Q4"})

    # Bait-and-switch payload change rejected
    with pytest.raises(ConfirmationError, match="payload mismatch"):
        store.consume(actor_a, token=tok, action="manage_forecast.lock", target="default", payload={"fiscal_period": "FY28 Q1"})

    # Wrong target rejected
    with pytest.raises(ConfirmationError, match="issued for"):
        store.consume(actor_a, token=tok, action="manage_forecast.lock", target="other", payload={"fiscal_period": "FY27 Q4"})

    # Valid exact consumption succeeds once; replay immediately fails
    store.consume(actor_a, token=tok, action="manage_forecast.lock", target="default", payload={"fiscal_period": "FY27 Q4"})
    with pytest.raises(ConfirmationError, match="unknown, expired, or already used"):
        store.consume(actor_a, token=tok, action="manage_forecast.lock", target="default", payload={"fiscal_period": "FY27 Q4"})

    # Expiry rejected
    issued_exp = store.issue(actor_a, action="a", target="t", payload={"x": 1}, summary="s")
    now_t["t"] += 61.0
    with pytest.raises(ConfirmationError, match="unknown, expired, or already used"):
        store.consume(actor_a, token=issued_exp["confirmation_token"], action="a", target="t", payload={"x": 1})


def test_f02_destructive_hints_and_confirmation_gates_on_postgres(pg_database_url: str):
    server_demo = create_server(demo=True)
    tools = {t.name: t for t in _list_tools(server_demo)}
    for name in ("manage_forecast", "manage_package_access", "publish_package", "set_package_version", "discard_draft"):
        assert tools[name].annotations is not None
        assert tools[name].annotations.destructive_hint is True, f"{name} must advertise destructive_hint=True"
        assert tools[name].annotations.model_dump(by_alias=True)["destructiveHint"] is True

    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Confirm Co')", (team_id,))
        owner_auth = LocalSingleTenantAuthProvider(
            team_id=team_id, actor_role="owner", actor_email="owner@confirm.test", pool=pool
        )
        server = create_server(auth_provider=owner_auth)

        # 1. patch_package defaults to draft even when auto-forking an official package
        draft_res = _call(
            server,
            "patch_package",
            {
                "package": "sales_analytics",
                "auto_fork_name": "confirm_pulse",
                "ops": [{"op": "set_config", "config": {"min_deal_amount": 5000}}],
            },
        ).structured_content
        assert draft_res["saved_to"] == "draft"
        assert draft_res["auto_forked"] is True

        # 2. patch_package with publish=True requires confirmation_token
        pub_prompt = _call(
            server,
            "patch_package",
            {
                "package": "confirm_pulse",
                "ops": [{"op": "set_config", "config": {"min_deal_amount": 6000}}],
                "publish": True,
            },
        ).structured_content
        assert pub_prompt["requires_confirmation"] is True
        pub_done = _call(
            server,
            "patch_package",
            {
                "package": "confirm_pulse",
                "ops": [{"op": "set_config", "config": {"min_deal_amount": 6000}}],
                "publish": True,
                "confirmation_token": pub_prompt["confirmation_token"],
            },
        ).structured_content
        assert pub_done["saved_to"] == "published"

        # 3. publish_package with workflow prompt change requires confirmation_token
        _call(
            server,
            "patch_package",
            {
                "package": "confirm_pulse",
                "ops": [
                    {
                        "op": "upsert_workflow",
                        "workflow": {
                            "id": "exec_brief",
                            "title": "Exec Brief",
                            "description": "Board summary",
                            "prompt_template": "Summarize pacing cleanly.",
                        },
                    }
                ],
                "publish": False,
            },
        )
        wf_prompt = _call(server, "publish_package", {"package": "confirm_pulse", "note": "add wf"}).structured_content
        assert wf_prompt["requires_confirmation"] is True
        assert "exec_brief" in wf_prompt["preview"]["changed_workflows"]
        wf_pub = _call(
            server,
            "publish_package",
            {
                "package": "confirm_pulse",
                "note": "add wf",
                "confirmation_token": wf_prompt["confirmation_token"],
            },
        ).structured_content
        assert wf_pub["ok"] is True

        # 4. manage_forecast(configure) + nudge default dry_run=True + live nudge & lock confirmation
        cfg_args = {
            "action": "configure",
            "program": "default",
            "payload": {
                "title": "Confirm Forecast",
                "nodes": [
                    {"node_key": "cro", "parent_key": None, "node_type": "rollup", "display_name": "CRO", "layer_label": "CRO", "owner_email": "owner@confirm.test"},
                    {"node_key": "rep1", "parent_key": "cro", "node_type": "rep", "display_name": "Rep 1", "layer_label": "AE", "owner_email": "rep1@confirm.test"},
                ],
            },
        }
        cfg_p = _call(server, "manage_forecast", cfg_args).structured_content
        assert cfg_p["requires_confirmation"] is True
        _call(server, "manage_forecast", {**cfg_args, "confirmation_token": cfg_p["confirmation_token"]})

        # Nudge defaults to dry_run=True (preview without sending)
        nudge_default = _call(server, "manage_forecast", {"action": "nudge", "program": "default", "payload": {}}).structured_content
        assert nudge_default["status"] == "preview"
        assert nudge_default["delivery_mode"] == "preview"

        # Live nudge (dry_run=False) requires confirmation_token
        live_nudge_prompt = _call(
            server,
            "manage_forecast",
            {"action": "nudge", "program": "default", "payload": {"dry_run": False}},
        ).structured_content
        assert live_nudge_prompt["requires_confirmation"] is True
        assert live_nudge_prompt["action"] == "manage_forecast.nudge"

        # Lock requires confirmation_token
        lock_prompt = _call(server, "manage_forecast", {"action": "lock", "program": "default"}).structured_content
        assert lock_prompt["requires_confirmation"] is True
        locked = _call(
            server,
            "manage_forecast",
            {"action": "lock", "program": "default", "confirmation_token": lock_prompt["confirmation_token"]},
        ).structured_content
        assert locked["status"] == "locked"
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.workspace_package_active WHERE team_id = %s", (team_id,))
            conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
        pool.close()


# =============================================================================
# F-06: Remove --bearer-token CLI flag, support _FILE, 401 IP rate limiting
# =============================================================================


def test_f06_cli_removes_bearer_token_flag_and_supports_token_file(tmp_path: Path):
    # --bearer-token CLI flag MUST be rejected so secrets never appear in `ps`
    with pytest.raises(SystemExit) as exc_info:
        mcp_cli.main(["--transport", "http", "--bearer-token", STRONG_TOKEN])
    assert exc_info.value.code == 2

    # FORKOPS_MCP_BEARER_TOKEN_FILE loads cleanly
    tok_file = tmp_path / "mcp_bearer.secret"
    tok_file.write_text(f"  {STRONG_TOKEN}\n", encoding="utf-8")
    assert mcp_cli.load_bearer_token_from_env({"FORKOPS_MCP_BEARER_TOKEN_FILE": str(tok_file)}) == STRONG_TOKEN

    # Empty or missing token file fails closed
    empty_file = tmp_path / "empty.secret"
    empty_file.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        mcp_cli.load_bearer_token_from_env({"FORKOPS_MCP_BEARER_TOKEN_FILE": str(empty_file)})
    with pytest.raises(ValueError, match="Failed to read"):
        mcp_cli.load_bearer_token_from_env({"FORKOPS_MCP_BEARER_TOKEN_FILE": str(tmp_path / "missing.secret")})


def test_f06_http_401_rate_limiter_throttles_with_429():
    app = create_http_app(
        demo=False,
        bearer_token=STRONG_TOKEN,
        resource="http://localhost:8080/mcp",
        auth_rate_limit_max_failures=3,
        auth_rate_limit_window_seconds=60.0,
    )
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "rl", "version": "1"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer wrong-token"}
    with TestClient(app, base_url="http://localhost:8080") as client:
        for _ in range(3):
            assert client.post("/mcp", json=init_req, headers=headers).status_code == 401
        throttled = client.post("/mcp", json=init_req, headers=headers)
        assert throttled.status_code == 429
        assert int(throttled.headers["retry-after"]) >= 1
        assert throttled.headers["cache-control"] == "no-store"


# =============================================================================
# F-12 & F-24: Non-owner empty row_scope isolation & deal drawer parity
# =============================================================================


def test_f12_non_owner_empty_row_scope_never_enters_org_tier(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Scope Co')", (team_id,))
    prog_id = uuid4()
    pg_conn.execute(
        "INSERT INTO public.forecast_programs (team_id, program_id, slug, title, timezone) VALUES (%s, %s, 'default', 'Sales', 'America/Chicago')",
        (team_id, prog_id),
    )
    cro_id, mgr_id, rep_a_id, rep_b_id = uuid4(), uuid4(), uuid4(), uuid4()
    for nid, pk, depth, lbl, ntype, dname, em in (
        (cro_id, None, 0, "CRO", "rollup", "CRO", "cro@scope.test"),
        (mgr_id, cro_id, 1, "Mgr", "rollup", "Mgr", "mgr@scope.test"),
        (rep_a_id, mgr_id, 2, "AE", "rep", "Alice", "alice@scope.test"),
        (rep_b_id, mgr_id, 2, "AE", "rep", "Bob", "bob@scope.test"),
    ):
        pg_conn.execute(
            """
            INSERT INTO public.forecast_hierarchy_nodes
              (team_id, program_id, node_id, node_key, parent_node_id, layer_depth, layer_label, node_type, display_name, owner_email)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (team_id, prog_id, nid, dname.lower(), pk, depth, lbl, ntype, dname, em),
        )

    # 1. Member with empty row_scope matched to rep node -> sees ONLY own rep node (never org, never peer Bob)
    alice_reader = Reader(pg_conn, team_id, actor_role="member", actor_email="alice@scope.test", row_scope={})
    res_alice = compute_human_forecast(alice_reader, params={"period": "FY27 Q4"}, row_scope={}, as_of="2026-11-18")
    summary_a = next(o for o in res_alice["outputs"] if o["id"] == "rollup_summary")["rows"][0]
    nodes_a = {r["node_key"] for r in next(o for o in res_alice["outputs"] if o["id"] == "hierarchy_rollup")["rows"]}
    assert summary_a["actor_scope_tier"] == "rep"
    assert nodes_a == {"alice"}

    # 2. Member with empty row_scope matched to manager node -> sees ONLY own manager subtree (never CRO)
    mgr_reader = Reader(pg_conn, team_id, actor_role="member", actor_email="mgr@scope.test", row_scope={})
    res_mgr = compute_human_forecast(mgr_reader, params={"period": "FY27 Q4"}, row_scope={}, as_of="2026-11-18")
    summary_m = next(o for o in res_mgr["outputs"] if o["id"] == "rollup_summary")["rows"][0]
    nodes_m = {r["node_key"] for r in next(o for o in res_mgr["outputs"] if o["id"] == "hierarchy_rollup")["rows"]}
    assert summary_m["actor_scope_tier"] == "manager"
    assert nodes_m == {"mgr", "alice", "bob"}

    # 3. Unmatched non-owner with empty row_scope -> fails closed (cannot_compute, zero org leak)
    outsider_reader = Reader(pg_conn, team_id, actor_role="member", actor_email="outsider@scope.test", row_scope={})
    res_out = compute_human_forecast(outsider_reader, params={"period": "FY27 Q4"}, row_scope={}, as_of="2026-11-18")
    assert res_out["status"] == "cannot_compute"

    # 4. Non-owner with no actor_email and empty row_scope -> fails closed (cannot_compute)
    anon_member = Reader(pg_conn, team_id, actor_role="member", actor_email=None, row_scope={})
    res_anon = compute_human_forecast(anon_member, params={"period": "FY27 Q4"}, row_scope={}, as_of="2026-11-18")
    assert res_anon["status"] == "cannot_compute"


def test_f24_deals_index_matches_sql_v_deals_row_scope():
    class _FakeReader:
        def rows(self, name: str):
            if name == "deals":
                return [
                    {"hubspot_id": "1", "dealname": "D1", "owner_email": "Alice@Co.Test ", "segment": "Enterprise", "dealtype": "New Business", "pipeline_id": ""},
                    {"hubspot_id": "2", "dealname": "D2", "owner_email": "alice@co.test", "segment": "SMB", "dealtype": "Enterprise", "pipeline_id": "default"},
                    {"hubspot_id": "3", "dealname": "D3", "owner_email": "bob@co.test", "segment": "Enterprise", "dealtype": "New Business", "pipeline_id": "pipe2"},
                ]
            return []

        def sync_state_map(self):
            return {}

    # segment must match d.segment (NOT dealtype!), and empty pipeline_id maps to 'default' (matching SQL v_deals)
    idx, total, _ = executor._build_deals_index(
        _FakeReader(),  # type: ignore[arg-type]
        {"owner_email": "alice@co.test", "segment": "enterprise", "pipeline_id": "default"},
    )
    assert total == 1
    assert list(idx.keys()) == ["1"]


# =============================================================================
# F-13, F-38, F-39: Forecast bounds/cycles, server-derived source, goal text caps
# =============================================================================


def test_f13_and_f38_forecast_bounds_cycle_restriction_and_server_source(pg_conn):
    team_id = uuid4()
    pg_conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Bounds Co')", (team_id,))
    owner_reader = Reader(pg_conn, team_id, actor_role="owner", actor_email="owner@bounds.test")
    forecast_service.configure_forecast_program(
        owner_reader,
        program="default",
        title="Bounds Forecast",
        nodes=[
            {"node_key": "cro", "parent_key": None, "node_type": "rollup", "display_name": "CRO", "layer_label": "CRO", "owner_email": "owner@bounds.test"},
            {"node_key": "rep1", "parent_key": "cro", "node_type": "rep", "display_name": "Rep 1", "layer_label": "AE", "owner_email": "rep1@bounds.test"},
        ],
    )

    # F-13: Forecast amount >= 1e14 rejected cleanly
    with pytest.raises(QueryError, match="100 trillion"):
        forecast_service.submit_forecast(
            owner_reader,
            program="default",
            node_key="rep1",
            most_likely_amount=Decimal("100000000000000"),
            now=datetime(2026, 11, 18, 15, 0, tzinfo=UTC),
        )

    # F-13: Non-owner submitting to a non-active historical/future cycle is denied
    rep_reader = Reader(pg_conn, team_id, actor_role="member", actor_email="rep1@bounds.test")
    with pytest.raises(AccessDeniedError, match="active open cycle"):
        forecast_service.submit_forecast(
            rep_reader,
            program="default",
            node_key="rep1",
            most_likely_amount=50000,
            fiscal_period="FY25 Q1",
            cycle_key="2024-W10",
            now=datetime(2026, 11, 18, 15, 0, tzinfo=UTC),
        )

    # F-38: MCP manage_forecast derives source server-side (ignores caller forgery of 'hubspot_baseline')
    sub = forecast_service.manage_forecast(
        rep_reader,
        action="submit",
        program="default",
        payload={"node_key": "rep1", "most_likely_amount": 50000, "source": "hubspot_baseline"},
        now=datetime(2026, 11, 18, 15, 0, tzinfo=UTC),
    )
    assert sub["source"] == "human_mcp"


def test_f38_and_f39_goals_server_source_and_length_caps(pg_database_url: str):
    # F-39: Explicit length caps on period, dimension_key, dimension_value, pipeline_id, citation_note
    with pytest.raises(GoalValidationError, match="period exceeds"):
        normalize_goal_row(GoalRow(period="P" * 65, dimension_type="team", dimension_value="team", amount=Decimal("100")))
    with pytest.raises(GoalValidationError, match="dimension_key exceeds"):
        normalize_goal_row(GoalRow(period="FY27 Q4", dimension_type="custom", dimension_key="k" * 65, dimension_value="x", amount=Decimal("100")))
    with pytest.raises(GoalValidationError, match="dimension_value exceeds"):
        normalize_goal_row(GoalRow(period="FY27 Q4", dimension_type="segment", dimension_value="v" * 257, amount=Decimal("100")))
    with pytest.raises(GoalValidationError, match="pipeline_id exceeds"):
        normalize_goal_row(GoalRow(period="FY27 Q4", dimension_type="team", dimension_value="team", pipeline_id="p" * 129, amount=Decimal("100")))
    with pytest.raises(GoalValidationError, match="citation_note exceeds"):
        normalize_goal_row(GoalRow(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("100"), citation_note="c" * 501))

    # F-38 + F-39 via live Postgres & MCP set_goals: note length cap + forged source='hubspot' forced to 'runtime'
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as conn:
            conn.execute("INSERT INTO public.workspaces (team_id, name) VALUES (%s, 'Goals F38')", (team_id,))
            with pytest.raises(GoalValidationError, match="note exceeds"):
                save_goals_slice(
                    conn,
                    team_id,
                    [GoalRow(period="FY27 Q4", dimension_type="team", dimension_value="team", amount=Decimal("100"))],
                    actor_email="owner@f38.test",
                    note="n" * 1001,
                )

        server = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="owner", actor_email="owner@f38.test", pool=pool
            )
        )
        _call(
            server,
            "set_goals",
            {
                "goals": [
                    {"period": "FY27 Q4", "dimension_type": "team", "amount": 500000, "source": "hubspot"}
                ],
                "source": "hubspot",
                "note": "Attempting source forgery",
            },
        )
        with pool.transaction(read_only=True) as conn:
            ver_row = conn.execute(
                "SELECT source FROM public.goal_versions WHERE team_id = %s ORDER BY version DESC LIMIT 1",
                (team_id,),
            ).fetchone()
            item_row = conn.execute(
                "SELECT source FROM public.goal_version_rows WHERE team_id = %s LIMIT 1",
                (team_id,),
            ).fetchone()
            assert ver_row["source"] == "runtime"
            assert item_row["source"] == "runtime"
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("DELETE FROM public.goal_active WHERE team_id = %s", (team_id,))
            conn.execute("DELETE FROM public.workspace_package_active WHERE team_id = %s", (team_id,))
            conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))
        pool.close()
