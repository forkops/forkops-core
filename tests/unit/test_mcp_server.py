"""Unit & ASGI tests for the Universal Lean MCP Server, Demo Mode, Headless Parity, and HTTP Auth (PR 8)."""

from __future__ import annotations

import base64
import gzip
import json
from typing import Any

import anyio
import pytest
from starlette.testclient import TestClient

from forkops_core.mcp import app_shell
from forkops_core.mcp.server import STAGE1_INSTRUCTIONS, create_server
from forkops_core.mcp.transport import AuthenticationError, create_http_app
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES

EXPECTED_MODEL_TOOLS = frozenset({
    "list_packages",
    "describe_package",
    "run_package",
    "run_workflow",
    "get_run",
    "query_workspace",
    "inspect_workspace",
    "fork_package",
    "patch_package",
    "diff_package",
    "publish_package",
    "discard_draft",
    "set_package_version",
    "rename_package",
    "customize_package",
    "get_goals",
    "set_goals",
    "get_workspace_profile",
    "save_workspace_profile",
    "manage_forecast",
    "manage_package_access",
})

EXPECTED_APP_ONLY_TOOLS = frozenset({
    "run_package_view",
    "get_package_deals",
    "get_pipeline_movement_range",
    "get_sync_status",
    "update_package_layout",
    "get_package_editor_state",
    "apply_package_edit",
    "get_goals_drawer",
    "save_goals_slice",
})

RETIRED_LEGACY_TOOLS = frozenset({
    "run_revenue_pulse",
    "prompt_package_edit",
    "get_goals_worksheet_url",
    "get_pacing",
    "get_lineage",
    "get_coverage_vs_stlq",
    "get_historical_pacing",
    "get_pipeline_movement",
    "get_revenue_pacing",
    "get_coverage",
    "get_sales_trends",
    "get_where_we_win",
    "get_context",
    "save_package",
    "preview_package",
})


def _call_tool_sync(server, name: str, arguments: dict[str, Any] | None = None):
    async def _run():
        return await server.call_tool(name, arguments or {})

    return anyio.run(_run)


def _list_tools_sync(server):
    async def _run():
        return await server.list_tools()

    return anyio.run(_run)


def test_universal_mcp_surface_budgets_and_zero_retired_tools():
    assert len(STAGE1_INSTRUCTIONS) <= 2_400, f"Instructions too long: {len(STAGE1_INSTRUCTIONS)} chars"
    assert "render at most one App frame per turn" in STAGE1_INSTRUCTIONS
    assert "include_ui=true" in STAGE1_INSTRUCTIONS
    assert "without calling list_packages first" in STAGE1_INSTRUCTIONS
    assert "never chain list_packages + run_package" in STAGE1_INSTRUCTIONS

    server = create_server(demo=True)
    tools = _list_tools_sync(server)
    tool_names = {t.name for t in tools}

    assert tool_names == (EXPECTED_MODEL_TOOLS | EXPECTED_APP_ONLY_TOOLS)
    assert not (tool_names & RETIRED_LEGACY_TOOLS)

    lp_tool = next(t for t in tools if t.name == "list_packages")
    assert "call run_package directly" in (lp_tool.description or "")

    rp_tool = next(t for t in tools if t.name == "run_package")
    assert "once per turn" in (rp_tool.description or "")
    assert "include_ui=false" in (rp_tool.description or "")
    assert "skip list_packages" in (rp_tool.description or "")

    # Verify visibility tags distinguish the 9 app-only tools cleanly.
    app_only_found = set()
    for t in tools:
        vis = ((t.meta or {}).get("ui") or {}).get("visibility")
        if vis == ["app"]:
            app_only_found.add(t.name)
    assert app_only_found == EXPECTED_APP_ONLY_TOOLS

    # Enforce strict tools/list wire budget (<= 38,000 B).
    serialized = json.dumps(
        [t.model_dump(by_alias=True, exclude_none=True) for t in tools],
        separators=(",", ":"),
    ).encode("utf-8")
    assert len(serialized) <= 38_000, f"tools/list JSON exceeded 38 KB budget: {len(serialized)} bytes"


def test_demo_mode_runs_all_official_packages_with_headless_parity():
    server = create_server(demo=True)

    # 1. list_packages exposes strictly the 2 official packages routed through universal run_package.
    list_res = _call_tool_sync(server, "list_packages")
    assert not list_res.is_error
    assert list_res.meta["ui"]["resourceUri"] == app_shell.URI
    assert list_res.meta["ui/resourceUri"] == app_shell.URI
    assert "sales_analytics" in list_res.content[0].text
    assert "sales_forecast" in list_res.content[0].text
    assert "at most one App frame per turn" in list_res.content[0].text
    pkgs = list_res.structured_content["packages"]
    assert {p["name"] for p in pkgs} == OFFICIAL_PACKAGE_NAMES == frozenset({"sales_analytics", "sales_forecast"})
    assert all(p["tool"] == "run_package" for p in pkgs)

    # 2. Every official package executes cleanly in memory (zero Postgres, zero Docker)
    #    with identical outputs in headless (include_ui=False) vs UI (include_ui=True) modes!
    for slug in sorted(OFFICIAL_PACKAGE_NAMES):
        desc = _call_tool_sync(server, "describe_package", {"package": slug})
        assert not desc.is_error
        assert desc.structured_content["name"] == slug
        assert desc.structured_content["spec_digest"]

        headless = _call_tool_sync(server, "run_package", {"package": slug, "include_ui": False})
        assert not headless.is_error, f"{slug} headless failed: {headless.content}"
        assert headless.meta is None
        assert len(headless.content) == 1
        assert headless.content[0].text.startswith("{"), f"{slug} headless content must emit JSON object"
        assert json.loads(headless.content[0].text) == headless.structured_content
        headless_bytes = len(json.dumps(headless.structured_content, default=str).encode("utf-8"))
        assert headless_bytes <= 120_000, f"{slug} headless exceeded 120 KB: {headless_bytes} B"

        ui_res = _call_tool_sync(server, "run_package", {"package": slug, "include_ui": True})
        assert not ui_res.is_error, f"{slug} UI failed: {ui_res.content}"
        assert ui_res.meta is not None
        assert ui_res.meta["ui"]["resourceUri"] == app_shell.URI
        assert ui_res.meta["ui/resourceUri"] == app_shell.URI
        assert len(ui_res.content) == 2, f"{slug} UI result must emit [banner, governed_narrative]"
        assert ui_res.content[0].text.startswith(f"Package v2 HTML App included for {slug}@")
        narrative_bytes = len(ui_res.content[1].text.encode("utf-8"))
        assert narrative_bytes <= 16_000, f"{slug} UI narrative exceeded 16 KB: {narrative_bytes} B"
        narrative = json.loads(ui_res.content[1].text)
        assert narrative["citation"] == ui_res.structured_content["package"]["citation"]
        assert narrative["headline"] == ui_res.structured_content["headline"]
        assert narrative["as_of"] == ui_res.structured_content["as_of"]
        assert isinstance(narrative["freshness"], dict)
        assert [o["id"] for o in narrative["outputs"]] == [o["id"] for o in ui_res.structured_content["outputs"]]
        if slug == "sales_analytics":
            assert isinstance(narrative.get("executive_kpis"), list) and len(narrative["executive_kpis"]) >= 4
            assert isinstance(narrative.get("overview"), dict) and "calendar" in narrative["overview"]
            assert isinstance(narrative.get("strategy_outlook"), dict) and narrative["strategy_outlook"]
            assert isinstance(narrative.get("analyst_brief"), dict) and narrative["analyst_brief"]
        packed = ui_res.meta["package_v2_payload"]
        assert packed["encoding"] == "gzip+base64"
        unpacked = json.loads(gzip.decompress(base64.b64decode(packed["data"])).decode("utf-8"))
        assert unpacked["schema_version"] == 2
        assert unpacked["package"]["name"] == slug
        assert unpacked["is_demo"] is True
        if slug == "sales_analytics":
            assert unpacked["workflows"] == []
            assert desc.structured_content.get("workflows", []) == []
        elif slug == "sales_forecast":
            assert len(unpacked["workflows"]) >= 1

        # Exact numeric & contract parity between headless and UI runs!
        assert headless.structured_content["package"]["citation"] == ui_res.structured_content["package"]["citation"]
        assert headless.structured_content["as_of"] == ui_res.structured_content["as_of"]
        assert headless.structured_content["headline"] == ui_res.structured_content["headline"]
        assert headless.structured_content["outputs"] == ui_res.structured_content["outputs"]


def test_demo_mode_read_tools_and_fail_closed_write_enforcement():
    server = create_server(demo=True)

    # Read tools succeed cleanly in memory.
    insp = _call_tool_sync(server, "inspect_workspace", {"include_samples": True})
    assert insp.structured_content["is_demo"] is True
    assert insp.structured_content["counts"]["deals"] >= 70
    assert "v_goals" in insp.structured_content["canonical_views"]

    goals = _call_tool_sync(server, "get_goals")
    # Demo actor is viewer (demo@fairharbor.example) -> sees team goals ONLY, never individual peers' quotas!
    assert goals.structured_content["count"] >= 1
    assert all(g["dimension_type"] == "team" for g in goals.structured_content["goals"])

    prof = _call_tool_sync(server, "get_workspace_profile")
    assert prof.structured_content["timezone"] == "America/Chicago"
    assert prof.structured_content["fiscal_year_start_month"] == 2

    deals = _call_tool_sync(server, "get_package_deals", {"package": "sales_analytics", "limit": 5})
    assert len(deals.structured_content["deals"]) == 5

    sync_st = _call_tool_sync(server, "get_sync_status")
    assert sync_st.structured_content["status"] == "idle"

    # Authoring guide & contract resources work cleanly.
    templates = {t.uri_template: t for t in server._resource_manager.list_templates()}
    resources = {str(r.uri): r for r in server._resource_manager.list_resources()}
    assert "forkops://harness/authoring-guide" in resources
    guide = resources["forkops://harness/authoring-guide"].fn()
    assert "v_goals" in guide
    assert "v_quotas" not in guide
    assert "prompt_package_edit" not in guide

    contract = json.loads(templates["forkops://packages/{package}/contract"].fn("sales_forecast"))
    assert contract["name"] == "sales_forecast"

    # Every mutating tool MUST fail closed in Zero-Auth Demo Mode!
    write_calls = [
        ("fork_package", {"source_package": "sales_analytics", "new_name": "hacked_fork"}),
        ("patch_package", {"package": "sales_analytics", "ops": [{"op": "set_config", "config": {}}]}),
        ("publish_package", {"package": "sales_analytics"}),
        ("discard_draft", {"package": "sales_analytics"}),
        ("set_package_version", {"package": "sales_analytics", "version": "v1"}),
        ("rename_package", {"package": "sales_analytics", "title": "Hacked"}),
        ("customize_package", {"package": "sales_analytics", "preset": "navy"}),
        ("set_goals", {"goals": [{"period": "FY27 Q4", "dimension_type": "team", "amount": 100}]}),
        ("save_workspace_profile", {"timezone": "UTC"}),
        ("manage_forecast", {"action": "lock", "program": "default"}),
        ("manage_package_access", {"package": "sales_analytics", "action": "add", "email": "a@b.com"}),
        ("update_package_layout", {"package": "sales_analytics", "changes": [{"block_id": "x", "hidden": True}]}),
        ("apply_package_edit", {"package": "sales_analytics", "ops": [{"op": "set_config", "config": {}}]}),
    ]
    for tool_name, args in write_calls:
        with pytest.raises(Exception, match="read-only|capability"):
            _call_tool_sync(server, tool_name, args)


def test_http_discovery_health_and_fail_closed_401_auth():
    # Non-demo HTTP refuses to boot with default local provider & no bearer token.
    with pytest.raises(ValueError, match="bearer_token"):
        create_http_app(demo=False)

    # 1. Authenticated Bearer HTTP server
    valid_token = "super-secret-local-token-0123456789abcdef"
    app = create_http_app(
        demo=False,
        bearer_token=valid_token,
        resource="http://localhost:8080/mcp",
    )

    with TestClient(app, base_url="http://localhost:8080") as client:
        # Public health & discovery endpoints return 200 with zero auth & zero tenant data.
        r_health = client.get("/healthz")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_ready = client.get("/readyz")
        assert r_ready.status_code == 200

        r_card = client.get("/.well-known/mcp.json")
        assert r_card.status_code == 200
        card = r_card.json()
        assert len(card["official_packages"]) == len(OFFICIAL_PACKAGE_NAMES)
        assert "run_revenue_pulse" not in card["capabilities"]["universal_tools"]
        assert "get_goals_worksheet_url" not in card["capabilities"]["universal_tools"]

        r_cat = client.get("/.well-known/forkops-packages.json")
        assert r_cat.status_code == 200
        assert {p["name"] for p in r_cat.json()["packages"]} == OFFICIAL_PACKAGE_NAMES

        r_llms = client.get("/llms.txt")
        assert r_llms.status_code == 200
        assert "sales_analytics@v1" in r_llms.text
        assert "sales_forecast@v1" in r_llms.text

        # Missing Authorization -> 401 fail closed!
        mcp_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        r_no_auth = client.post("/mcp", json=mcp_req, headers={"Accept": "application/json, text/event-stream"})
        assert r_no_auth.status_code == 401
        assert "Bearer" in r_no_auth.headers["www-authenticate"]
        assert r_no_auth.headers["cache-control"] == "no-store"

        # Wrong Bearer token -> 401!
        r_bad = client.post(
            "/mcp",
            json=mcp_req,
            headers={"Authorization": "Bearer wrong-token", "Accept": "application/json, text/event-stream"},
        )
        assert r_bad.status_code == 401

        # Query-string token -> strictly rejected with 401 even if header is valid!
        r_qs = client.post(
            f"/mcp?access_token={valid_token}",
            json=mcp_req,
            headers={"Authorization": f"Bearer {valid_token}", "Accept": "application/json, text/event-stream"},
        )
        assert r_qs.status_code == 401

        # Valid Bearer token -> passes middleware cleanly!
        r_ok = client.post(
            "/mcp",
            json=mcp_req,
            headers={"Authorization": f"Bearer {valid_token}", "Accept": "application/json, text/event-stream"},
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["result"]["serverInfo"]["name"] == "ForkOps Core"


def test_http_custom_auth_provider_rejection_and_zero_auth_demo_http():
    class RejectingProvider:
        provider_id = "cloud_oauth_stub"

        def resolve_actor(self, *, headers=None, transport="http"):
            raise AuthenticationError("Invalid OAuth token")

        def check_capability(self, actor, level):
            return True, None

        def check_package_access(self, reader, actor, package_name, *, require_owner=False):
            raise NotImplementedError

        def open_reader(self, actor):
            raise NotImplementedError

        def open_writer(self, actor):
            raise NotImplementedError

    cloud_app = create_http_app(auth_provider=RejectingProvider(), demo=False)
    demo_app = create_http_app(demo=True)

    with TestClient(cloud_app, base_url="http://localhost:8080") as c1:
        r = c1.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401

    with TestClient(demo_app, base_url="http://localhost:8080") as c2:
        r_card = c2.get("/.well-known/mcp.json")
        assert r_card.status_code == 200
        assert r_card.json()["authentication"]["type"] == "none"

        r_list = c2.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert r_list.status_code == 200
        tools = r_list.json()["result"]["tools"]
        assert len(tools) == len(EXPECTED_MODEL_TOOLS | EXPECTED_APP_ONLY_TOOLS)


def _unpack_v2_payload(tool_res) -> dict[str, Any]:
    assert tool_res.meta is not None
    packed = tool_res.meta["package_v2_payload"]
    assert packed["encoding"] == "gzip+base64"
    return json.loads(gzip.decompress(base64.b64decode(packed["data"])).decode("utf-8"))


def test_all_official_packages_populate_sep1865_shell_blocks_without_unavailable_or_stale():
    """Regression guard: both official packages render real SEP-1865 payloads with zero unavailable/stale."""
    server = create_server(demo=True)

    for slug in sorted(OFFICIAL_PACKAGE_NAMES):
        ui_res = _call_tool_sync(server, "run_package", {"package": slug, "include_ui": True})
        assert not ui_res.is_error, f"{slug} UI failed: {ui_res.content}"
        payload = _unpack_v2_payload(ui_res)

        # Demo workspaces NEVER flash a yellow Stale badge on static FairHarbor fixtures.
        assert payload["is_demo"] is True
        assert payload["freshness"]["stale"] is False, f"{slug} unexpectedly marked stale"
        assert payload["pipeline_label"] == "FairHarbor Sales"

        views = payload["views"]
        assert len(views) >= 1
        datasets = payload["datasets"]
        queries = payload["queries"]

        if slug == "sales_analytics":
            bd = payload.get("base_dashboard")
            assert isinstance(bd, dict), "sales_analytics missing base_dashboard for native SEP-1865 shell blocks"
            assert bd["header"]["stale"] is False
            assert bd["header"]["is_demo"] is True

            # Story block (native_story)
            hero = bd.get("hero")
            assert isinstance(hero, dict) and hero.get("headline") and hero.get("value")
            assert hero.get("progress") is not None
            assert isinstance(hero.get("ledger"), list) and len(hero["ledger"]) >= 2

            # KPI strip (native_kpi_strip)
            kpis = bd.get("executive_kpis")
            assert isinstance(kpis, list) and len(kpis) == 4
            for kpi in kpis:
                assert kpi["value"] != "Unavailable", f"sales_analytics KPI {kpi['id']} unavailable"

            # Default Sales Analytics view renders Story + KPI strip + 3 native cards
            # (pacing, pipeline_movement, where_we_win); coverage & sales_trends are opt-in.
            rp_blocks = views[0].get("blocks") or []
            rp_native_metrics = [
                b.get("metric") or str(b.get("card") or "").removeprefix("sales_analytics:")
                for b in rp_blocks
                if b.get("kind") == "native_card"
            ]
            assert rp_native_metrics == ["pacing", "pipeline_movement", "where_we_win"]
            assert "coverage" not in rp_native_metrics
            assert "sales_trends" not in rp_native_metrics

            bd_cards = bd.get("cards") or {}
            assert set(bd_cards.keys()) == {"pacing", "pipeline_movement", "where_we_win"}
            assert "coverage" not in bd_cards
            assert "sales_trends" not in bd_cards
            assert [s["metric"] for s in (bd.get("template") or {}).get("slots") or []] == [
                "pacing",
                "pipeline_movement",
                "where_we_win",
            ]

            cards = {**bd_cards, **(payload.get("starter_cards") or {})}
            assert "coverage" not in cards
            assert "sales_trends" not in cards
            for metric in ("pacing", "pipeline_movement", "where_we_win"):
                card = cards.get(metric)
                assert isinstance(card, dict), f"revenue_pulse missing native_card '{metric}'"
                assert card["state"] == "ready", f"revenue_pulse card '{metric}' state={card['state']!r}"
                assert card.get("chart_state") in {None, "ready"}, (
                    f"revenue_pulse card '{metric}' chart_state={card.get('chart_state')!r}"
                )
                assert card.get("headline"), f"revenue_pulse card '{metric}' missing headline"
                assert len(card.get("charts") or []) >= 1, f"revenue_pulse card '{metric}' missing SVG charts"
                assert len((card.get("table") or {}).get("rows") or []) >= 1, (
                    f"revenue_pulse card '{metric}' has empty table rows"
                )

            # Pipeline movement presets all ready (day, yesterday, week, mtd, qtd)
            bridge = cards["pipeline_movement"].get("bridge") or {}
            for win_key in ("day", "yesterday", "week", "mtd", "qtd"):
                assert win_key in bridge and bridge[win_key]["state"] == "ready", (
                    f"pipeline_movement window '{win_key}' not ready: {bridge.get(win_key)}"
                )

            # All 5 canonical base:* datasets populated for promoted blocks / forks
            for base_ds in (
                "base:pacing",
                "base:pipeline_movement",
                "base:coverage",
                "base:sales_trends",
                "base:where_we_win",
            ):
                assert base_ds in datasets and len(datasets[base_ds]["rows"]) >= 1, (
                    f"revenue_pulse missing or empty dataset '{base_ds}'"
                )

            # Dynamic Q+1 forward coverage calibrated cleanly
            fc_out = next((o for o in ui_res.structured_content["outputs"] if o["id"] == "forward_coverage"), None)
            assert fc_out is not None and fc_out["data"]["status"] == "ok"
        else:
            # Every block across every view of all 6 Base Engine packages resolves real non-empty datasets.
            for view_def in views:
                for blk in view_def.get("blocks") or []:
                    ds_refs: list[str] = []
                    if isinstance(blk.get("dataset"), str):
                        ds_refs.append(blk["dataset"])
                    for extra_ds in blk.get("datasets") or []:
                        if isinstance(extra_ds, str):
                            ds_refs.append(extra_ds)
                    for ds_name in ds_refs:
                        assert ds_name in datasets, f"{slug}/{view_def['id']}/{blk['id']} missing dataset '{ds_name}'"
                        assert ds_name in queries, f"{slug}/{view_def['id']}/{blk['id']} missing query '{ds_name}'"
                        assert datasets[ds_name]["error"] is None if "error" in datasets[ds_name] else True
                        assert len(datasets[ds_name]["rows"]) >= 1, (
                            f"{slug}/{view_def['id']}/{blk['id']} has 0 rows in dataset '{ds_name}'"
                        )

            # Five-primitive unified forecast engine includes populated diagnostics & outputs.
            if slug == "sales_forecast":
                assert isinstance(payload.get("diagnostics"), dict)
                assert payload["diagnostics"].get("status") == "ok"
                assert len(payload["outputs"]) >= 4


def test_revenue_pulse_movement_range_and_owner_plan_q_plus_one_and_live_staleness():
    """Verify custom movement range, owner Plan Q+1 recommendation, and live non-demo staleness."""
    from datetime import UTC, datetime, timedelta

    from forkops_core.mcp import sync_refresh
    from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
    from forkops_core.mcp.executor import execute_package
    from forkops_core.protocols.auth import ActorContext

    server = create_server(demo=True)

    # 1. Custom date-range What Moved bridge works end-to-end on FairHarbor snapshots.
    mv_res = _call_tool_sync(
        server,
        "get_pipeline_movement_range",
        {"start_date": "2026-11-12", "end_date": "2026-11-18", "package": "sales_analytics"},
    )
    assert not mv_res.is_error
    mv = mv_res.structured_content
    assert mv["window"]["state"] == "ready"
    assert len(mv["window"]["buckets"]) >= 5
    assert mv["period"] == "FY27 Q4"
    assert mv["meta"]["pipeline"]

    # 2. Owner execution of sales_analytics exposes Plan Q+1 recommendation inside base_dashboard.
    auth = DemoMemoryAuthProvider()
    base_actor = auth.resolve_actor()
    owner_actor = ActorContext(
        team_id=base_actor.team_id,
        actor_role="owner",
        actor_email="owner@fairharbor.example",
        scopes=("packages:run",),
        row_scope={},
        permission_aware_sync=False,
        is_demo=False,
    )
    reader = DemoMemoryReader(owner_actor)
    # Mark non-demo workspace metadata so owner live path populates recommended_views cleanly
    reader._tables = {**reader._tables, "workspaces": [{**reader._tables["workspaces"][0], "metadata": {}}]}
    ui_owner = execute_package(reader, package="sales_analytics", include_ui=True)
    packed = ui_owner["meta"]["package_v2_payload"]
    unpacked = json.loads(gzip.decompress(base64.b64decode(packed["data"])).decode("utf-8"))
    recs = unpacked["base_dashboard"].get("recommended_views") or []
    plan_q1 = next((r for r in recs if r.get("horizon") == "next_quarter" or r.get("cta_label") == "Plan Q+1"), None)
    assert plan_q1 is not None
    assert all("q_plus_one_plan" not in str(r.get("prompt") or "") for r in recs)
    assert all("Run workflow" not in str(r.get("prompt") or "") for r in recs)

    # 3. Non-demo stale sync timestamps STILL report stale=True (demo suppression never hides real staleness).
    now = datetime(2026, 12, 14, 16, 0, tzinfo=UTC)
    old_poll = now - timedelta(hours=36)
    fresh_poll = now - timedelta(minutes=5)
    assert sync_refresh.is_state_stale({}, old_poll, is_demo=False, now=now) is True
    assert sync_refresh.is_state_stale({}, old_poll, is_demo=True, now=now) is False
    assert sync_refresh.is_state_stale({}, fresh_poll, is_demo=False, now=now) is False
    assert sync_refresh.is_state_stale({"stale": "true"}, fresh_poll, is_demo=True, now=now) is True
    # Schedule-aware next_sync_at grace check
    future_next = (now + timedelta(hours=1)).isoformat()
    past_next = (now - timedelta(minutes=30)).isoformat()
    assert sync_refresh.is_state_stale({"hubspot.next_sync_at": future_next}, old_poll, is_demo=False, now=now) is False
    assert sync_refresh.is_state_stale({"hubspot.next_sync_at": past_next}, fresh_poll, is_demo=False, now=now) is True


def test_revenue_pulse_opt_in_coverage_and_sales_trends_for_forks():
    """Opt-in forks/requests can still render coverage and sales_trends native cards cleanly."""
    from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
    from forkops_core.mcp.executor import _default_revenue_pulse_views
    from forkops_core.mcp.revenue_presentation import dashboard_builder
    from forkops_core.packages.official import import_official_engine

    actor = DemoMemoryAuthProvider().resolve_actor()
    reader = DemoMemoryReader(actor)
    rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")
    rp_res = rp_adapter.run_revenue_pulse(reader, as_of="2026-11-18")

    # 1. Default fallback (metrics=None, base_views=None) keeps 3-card default.
    default_bundle = dashboard_builder.build_revenue_pulse_bundle(reader, rp_res, metrics=None)
    assert set(default_bundle["base_dashboard"]["cards"].keys()) == {
        "pacing",
        "pipeline_movement",
        "where_we_win",
    }
    default_fallback_blocks = _default_revenue_pulse_views({})[0]["blocks"]
    assert [b["metric"] for b in default_fallback_blocks if b["kind"] == "native_card"] == [
        "pacing",
        "pipeline_movement",
        "where_we_win",
    ]

    # 2. Explicit opt-in via metrics or base_views.enabled renders coverage + sales_trends cards.
    opt_in_bv = {"enabled": ["pacing", "coverage", "sales_trends", "where_we_win"]}
    opt_in_blocks = _default_revenue_pulse_views({"base_views": opt_in_bv})[0]["blocks"]
    assert [b["metric"] for b in opt_in_blocks if b["kind"] == "native_card"] == [
        "pacing",
        "coverage",
        "sales_trends",
        "where_we_win",
    ]
    opt_in_bundle = dashboard_builder.build_revenue_pulse_bundle(
        reader,
        rp_res,
        metrics=None,
        base_views=opt_in_bv,
    )
    opt_cards = opt_in_bundle["base_dashboard"]["cards"]
    assert set(opt_cards.keys()) == {"pacing", "coverage", "sales_trends", "where_we_win"}
    for m in ("coverage", "sales_trends"):
        assert opt_cards[m]["state"] == "ready"
        assert len(opt_cards[m].get("charts") or []) >= 1
        assert len((opt_cards[m].get("table") or {}).get("rows") or []) >= 1


def test_deferred_packages_absent_from_registry_mcp_and_cli(tmp_path):
    """play_calling, mbr_qbr, and territory_design are completely absent from Core, MCP, and CLI."""
    import asyncio
    import io

    from mcp.server.mcpserver.exceptions import ToolError

    from forkops_core.cli.sync_cmds import run_pull
    from forkops_core.mcp.discovery import official_packages_payload
    from forkops_core.packages.registry import BASE_ENGINE_NAMES, get_base_engine

    expected_two = frozenset({"sales_analytics", "sales_forecast"})
    retired_and_deferred = (
        "revenue_pulse",
        "ml_forecast",
        "human_forecast",
        "forecast_call",
        "play_calling",
        "mbr_qbr",
        "territory_design",
    )

    assert OFFICIAL_PACKAGE_NAMES == expected_two
    assert BASE_ENGINE_NAMES == frozenset({"sales_forecast"})

    server = create_server(demo=True)

    async def _run():
        list_res = await server.call_tool("list_packages", {})
        listed = {p["name"] for p in list_res.structured_content["packages"]}
        assert listed == expected_two
        for slug in retired_and_deferred:
            assert slug not in listed
            assert get_base_engine(slug) is None
            with pytest.raises(ToolError):
                await server.call_tool("run_package", {"package": slug, "include_ui": False})

    asyncio.run(_run())

    catalog_names = {p["name"] for p in official_packages_payload()}
    assert catalog_names == expected_two
    for slug in retired_and_deferred:
        assert slug not in catalog_names
        buf = io.StringIO()
        rc = run_pull(package=slug, out_dir=tmp_path, stream=buf)
        assert rc != 0, f"forkops pull {slug} should fail cleanly"


def test_revenue_pulse_presentation_polish_preserves_honesty():
    """Verify P0 #4 Y-axis margin, P1 #9 omitted empty comparison col & n<5 table, and P1 #10 mix trim."""
    from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
    from forkops_core.mcp.revenue_presentation import dashboard_builder
    from forkops_core.packages.official import import_official_engine

    actor = DemoMemoryAuthProvider().resolve_actor()
    reader = DemoMemoryReader(actor)
    rp_adapter = import_official_engine("sales_analytics", "pulse_adapter")
    rp_res = rp_adapter.run_revenue_pulse(reader, as_of="2026-11-18")
    bundle = dashboard_builder.build_revenue_pulse_bundle(reader, rp_res, metrics=None)
    cards = bundle["base_dashboard"]["cards"]

    # P0 #4: Merged pacing chart dynamically widens left margin for $1.25M tick label (left >= 58).
    pacing_chart = cards["pacing"]["charts"][0]
    base_line = next(s for s in pacing_chart["shapes"] if s["kind"] == "line" and s["attrs"].get("class") == "base")
    assert base_line["attrs"]["x1"] >= 58

    # P1 #9A: All-null comparison period (FY26 Q4) omitted from pacing table columns & honestly disclosed.
    pacing_col_keys = [c["key"] for c in cards["pacing"]["table"]["columns"]]
    assert "same_quarter_last_year" not in pacing_col_keys
    assert "FY26 Q4: no history" in cards["pacing"]["table_label"]
    for row in cards["pacing"]["table"]["rows"]:
        for key in pacing_col_keys:
            assert row["cells"][key]["display"] != "Unavailable"

    # P1 #9B: Where we win raw table displays n<5 / n<2 (never "Unavailable") while keeping value=None.
    www_rows = cards["where_we_win"]["table"]["rows"]
    low_sample_rows = [r for r in www_rows if r["cells"]["win_rate_pct"]["value"] is None]
    assert len(low_sample_rows) >= 1
    for r in low_sample_rows:
        assert r["cells"]["win_rate_pct"]["display"] in {"n<2", "n<5", "—"}
        assert r["cells"]["win_rate_pct"]["display"] != "Unavailable"

    # P1 #10: Quarterly mix trims leading $0 quarters (FY27 Q1/Q2) and adds "History starts FY27 Q3." footnote.
    choice0 = cards["where_we_win"]["explorer"]["choices"][0]
    mix_lens = next(ln for ln in choice0["lenses"] if ln["id"] == "mix")
    mix_chart = mix_lens["charts"][0]
    mix_texts = [s.get("text", "") for s in mix_chart["shapes"] if s["kind"] == "text"]
    assert "FY27 Q1" not in mix_texts
    assert "FY27 Q2" not in mix_texts
    assert "FY27 Q3" in mix_texts
    assert "History starts FY27 Q3." in mix_chart["note"]

