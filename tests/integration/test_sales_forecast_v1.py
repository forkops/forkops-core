"""Production v1 Integration & Contract Suite for `sales_forecast@v1` (P0-1..P0-5, P1-1..P1-5).

Verifies end-to-end against live vanilla PostgreSQL 16+ (with NOBYPASSRLS + FORCE RLS):
  - P0-1: 2-step F-02 `confirmation_required` flow for `configure`, `lock`, and `nudge` (`dry_run=False`).
  - P0-2: Automatic post-lock week rollover (Week N locked -> Week N+1 opens with locked Week N as prior).
  - P0-3: Automated cadence worker (`run_forecast_cadence_pass`) running as least-privilege `forkops_worker`
          under `NOBYPASSRLS` + `FORCE RLS` (`0008_worker_forecast_cadence.sql`), plus polling-loop
          throttling and error isolation from CRM sync.
  - P0-4: Day-1 unconfigured (`auto_derived`) onboarding: owner auto-bootstrap on first `submit`,
          non-owner fail-closed.
  - P0-5: Full RBAC matrix (`owner`, `member` manager, `member` rep, `viewer`) across `submit`,
          `link_thread`, `nudge`, `lock`, and `configure`.
  - P1-1: Period & past-week cycle selector (`available_periods`, `available_cycles`, `cycle_key`).
  - P1-2: Interactive Call Decisions Ledger non-destructive `call_actions` and `field_insights` merge
          + `id`-based status toggle + explicit `replace_call_actions=True`.
  - P1-3: Adaptive SMB deal floor (`resolve_adaptive_deal_floor`) scaling down for SMB teams while
          preserving the $25K cap for mid-market/enterprise teams.
  - P1-5: Bitemporal `deal_versions_as_of` What-Moved bridge capturing mid-week deleted deals.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from packages.sales_forecast.engine._signals import resolve_adaptive_deal_floor
from packages.sales_forecast.engine.compute import compute_sales_forecast
from psycopg.rows import dict_row

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.connectors.sync.schedule import WorkerHealthState, run_polling_loop
from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.mcp.server import create_server
from forkops_core.notifications.cadence import run_forecast_cadence_pass
from forkops_core.observability import connect_postgres


def _call(server, tool_name: str, args: dict | None = None):
    return asyncio.run(server.call_tool(tool_name, args or {}))


def _seed_workspace(conn, team_id: UUID, *, name: str = "Forecast V1 Co") -> Store:
    store = Store(conn, team_id)
    store.ensure_workspace(name=name, timezone="America/Chicago")
    store.set_state("hubspot.portal_id", "9400400", observed_at=datetime(2026, 11, 18, 12, 0, tzinfo=UTC))
    store.set_state("hubspot.pipeline_id", "default", observed_at=datetime(2026, 11, 18, 12, 0, tzinfo=UTC))
    store.set_state("hubspot.last_poll_at", "2026-11-18T12:00:00+00:00", observed_at=datetime(2026, 11, 18, 12, 0, tzinfo=UTC))
    conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (team_id, fiscal_year_start_month, default_pipeline_id)
        VALUES (%s, 2, 'default')
        ON CONFLICT (team_id) DO UPDATE SET
          fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
          default_pipeline_id = EXCLUDED.default_pipeline_id
        """,
        (team_id,),
    )
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    store.upsert_many(
        "reps",
        ("email",),
        [
            {"hubspot_owner_id": "o_vp", "name": "Dana Voss", "email": "vp@v1.test", "synced_at": now},
            {"hubspot_owner_id": "o_east", "name": "Alex East", "email": "east@v1.test", "synced_at": now},
            {"hubspot_owner_id": "o_west", "name": "Pat West", "email": "west@v1.test", "synced_at": now},
            {"hubspot_owner_id": "o_maya", "name": "Maya Chen", "email": "maya@v1.test", "synced_at": now},
            {"hubspot_owner_id": "o_sam", "name": "Sam Ortiz", "email": "sam@v1.test", "synced_at": now},
        ],
    )
    deals: list[dict] = []
    # Seed 8 historical closed deals so ML calibrates cleanly
    for i in range(8):
        won = i < 5
        deals.append(
            {
                "hubspot_id": f"hist_{i}",
                "dealname": f"Hist Deal {i}",
                "amount": Decimal("60000"),
                "dealstage": "Closed won" if won else "Closed lost",
                "pipeline_id": "default",
                "owner_id": "o_maya" if i % 2 == 0 else "o_sam",
                "owner_email": "maya@v1.test" if i % 2 == 0 else "sam@v1.test",
                "createdate": datetime(2026, 8, 1 + i, 12, 0, tzinfo=UTC),
                "closedate": datetime(2026, 9, 10 + i, 12, 0, tzinfo=UTC),
                "synced_at": now,
            }
        )
    # Seed current-quarter Q4 won + open deals for Maya and Sam
    deals.extend(
        [
            {
                "hubspot_id": "q4_won_maya",
                "dealname": "Acme Expansion",
                "amount": Decimal("90000"),
                "dealstage": "Closed won",
                "pipeline_id": "default",
                "owner_id": "o_maya",
                "owner_email": "maya@v1.test",
                "createdate": datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
                "closedate": datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
                "synced_at": now,
            },
            {
                "hubspot_id": "q4_open_maya",
                "dealname": "Initech Platform",
                "amount": Decimal("140000"),
                "dealstage": "Negotiation",
                "pipeline_id": "default",
                "owner_id": "o_maya",
                "owner_email": "maya@v1.test",
                "forecast_category": "commit",
                "createdate": datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
                "closedate": datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
                "synced_at": now,
            },
            {
                "hubspot_id": "q4_open_sam",
                "dealname": "Globex Annual",
                "amount": Decimal("110000"),
                "dealstage": "Proposal",
                "pipeline_id": "default",
                "owner_id": "o_sam",
                "owner_email": "sam@v1.test",
                "forecast_category": "most_likely",
                "createdate": datetime(2026, 10, 8, 12, 0, tzinfo=UTC),
                "closedate": datetime(2026, 12, 22, 12, 0, tzinfo=UTC),
                "synced_at": now,
            },
        ]
    )
    store.upsert_many("deals", ("hubspot_id",), deals)
    return store


def _configure_3layer_via_mcp(owner_srv) -> dict:
    payload = {
        "program": "default",
        "title": "Sales Forecast",
        "cadence": "weekly",
        "final_due_weekday": 2,
        "final_due_time_local": "17:00",
        "timezone": "America/Chicago",
        "nodes": [
            {"node_key": "vp_org", "display_name": "Dana Voss", "node_type": "rollup", "layer_depth": 0, "layer_label": "VP", "owner_email": "vp@v1.test"},
            {"node_key": "mgr_east", "parent_node_key": "vp_org", "display_name": "Alex East", "node_type": "rollup", "layer_depth": 1, "layer_label": "Manager", "owner_email": "east@v1.test"},
            {"node_key": "mgr_west", "parent_node_key": "vp_org", "display_name": "Pat West", "node_type": "rollup", "layer_depth": 1, "layer_label": "Manager", "owner_email": "west@v1.test"},
            {"node_key": "rep_maya", "parent_node_key": "mgr_east", "display_name": "Maya Chen", "node_type": "rep", "layer_depth": 2, "layer_label": "AE", "owner_email": "maya@v1.test"},
            {"node_key": "rep_sam", "parent_node_key": "mgr_west", "display_name": "Sam Ortiz", "node_type": "rep", "layer_depth": 2, "layer_label": "AE", "owner_email": "sam@v1.test"},
        ],
    }
    step1 = _call(owner_srv, "manage_forecast", {"action": "configure", "payload": payload}).structured_content
    assert step1["status"] == "confirmation_required"
    assert step1["requires_confirmation"] is True
    tok = step1["confirmation_token"]
    assert tok.startswith("fok_conf_")
    step2 = _call(
        owner_srv,
        "manage_forecast",
        {"action": "configure", "payload": payload, "confirmation_token": tok},
    ).structured_content
    assert step2["status"] == "configured"
    return step2


# ── P0-1, P0-2, P0-5, P1-1, P1-2: Full MCP Server Lifecycle & RBAC Matrix ────


def test_p0_1_p0_2_p0_5_p1_1_p1_2_end_to_end_lifecycle_and_rbac(pg_database_url: str, monkeypatch):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    dispatched_emails: list[dict] = []

    def _mock_resend_handler(request: httpx.Request) -> httpx.Response:
        dispatched_emails.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": f"re_msg_{len(dispatched_emails)}"})

    # Freeze forecast_service clock deterministically to Wed 2026-11-18 (FY27 Q4, ISO week 2026-W47)
    import forkops_core.mcp.forecast_service as fsvc_mod

    frozen_now = datetime(2026, 11, 18, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(fsvc_mod, "_now_utc", lambda now=None: frozen_now if now is None else now.astimezone(UTC))

    # Inject Resend env + mock httpx transport cleanly for nudge tests
    monkeypatch.setenv("RESEND_API_KEY", "re_test_v1_key")
    monkeypatch.setenv("FORKOPS_EMAIL_FROM", "forecast@v1.test")
    monkeypatch.setenv("FORKOPS_ALLOWED_EMAIL_DOMAINS", "v1.test")
    import forkops_core.notifications.resend as resend_mod

    orig_client = resend_mod.httpx.Client

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_mock_resend_handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(resend_mod.httpx, "Client", _patched_client)

    try:
        with pool.transaction(read_only=False) as conn:
            _seed_workspace(conn, team_id)

        owner_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="owner", actor_email="vp@v1.test", pool=pool
            )
        )
        mgr_east_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="member", actor_email="east@v1.test", pool=pool
            )
        )
        rep_maya_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="member", actor_email="maya@v1.test", pool=pool
            )
        )
        viewer_maya_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="viewer", actor_email="maya@v1.test", pool=pool
            )
        )

        # P0-1: 2-step configure through server.py
        _configure_3layer_via_mcp(owner_srv)

        # P0-5: Viewer is strictly read-only across all write actions & sees can_submit=False
        v_run = _call(viewer_maya_srv, "run_package", {"package": "sales_forecast", "params": {"as_of": "2026-11-18"}, "include_ui": False}).structured_content
        assert v_run["diagnostics"]["can_submit"] is False
        assert v_run["diagnostics"]["can_write"] is False
        assert v_run["diagnostics"]["can_nudge"] is False
        for action, pl in (
            ("submit", {"node_key": "rep_maya", "most_likely_amount": 200000, "as_of": "2026-11-18"}),
            ("link_thread", {"node_key": "rep_maya", "claude_thread_url": "https://claude.ai/chat/11111111-1111-1111-1111-111111111111"}),
            ("nudge", {"target_node_keys": ["rep_maya"], "dry_run": True}),
            ("lock", {"cycle_key": "2026-W47", "fiscal_period": "FY27 Q4"}),
            ("configure", {"title": "Hijacked"}),
        ):
            with pytest.raises(Exception, match="Viewers cannot|read-only|capability|owner|Access"):
                _call(viewer_maya_srv, "manage_forecast", {"action": action, "payload": pl})

        # P0-5 + P0-1: Member manager CAN nudge unsubmitted subordinate with 2-step confirmation,
        # CANNOT nudge outside subtree or lock
        mgr_run = _call(mgr_east_srv, "run_package", {"package": "sales_forecast", "params": {"as_of": "2026-11-18"}, "include_ui": False}).structured_content
        assert mgr_run["diagnostics"]["can_submit"] is True
        assert mgr_run["diagnostics"]["can_nudge"] is True
        assert mgr_run["diagnostics"]["can_write"] is False

        nudge_p1 = _call(
            mgr_east_srv,
            "manage_forecast",
            {
                "action": "nudge",
                "payload": {"target_node_keys": ["rep_maya"], "dry_run": False, "cycle_key": "2026-W47", "fiscal_period": "FY27 Q4"},
            },
        ).structured_content
        assert nudge_p1["status"] == "confirmation_required"
        assert nudge_p1["requires_confirmation"] is True
        assert len(dispatched_emails) == 0  # Nothing sent before confirmation!

        nudge_p2 = _call(
            mgr_east_srv,
            "manage_forecast",
            {
                "action": "nudge",
                "payload": {"target_node_keys": ["rep_maya"], "dry_run": False, "cycle_key": "2026-W47", "fiscal_period": "FY27 Q4"},
                "confirmation_token": nudge_p1["confirmation_token"],
            },
        ).structured_content
        assert nudge_p2["status"] == "sent"
        assert nudge_p2["sent_count"] == 1
        assert len(dispatched_emails) == 1
        assert dispatched_emails[0]["to"] == ["maya@v1.test"]

        # Member manager CANNOT nudge outside subtree (`rep_sam` or `mgr_west`) and CANNOT lock
        with pytest.raises(Exception, match="Not authorized|Access|subtree|outside"):
            _call(
                mgr_east_srv,
                "manage_forecast",
                {"action": "nudge", "payload": {"target_node_keys": ["rep_sam"], "dry_run": False, "cycle_key": "2026-W47"}},
            )
        with pytest.raises(Exception, match="Access|owner|capability"):
            _call(mgr_east_srv, "manage_forecast", {"action": "lock", "payload": {"cycle_key": "2026-W47", "fiscal_period": "FY27 Q4"}})

        # P0-5: Member rep CAN submit own node & link_thread, CANNOT nudge/lock/configure/submit peers
        rep_sub = _call(
            rep_maya_srv,
            "manage_forecast",
            {
                "action": "submit",
                "payload": {
                    "node_key": "rep_maya",
                    "fiscal_period": "FY27 Q4",
                    "cycle_key": "2026-W47",
                    "commit_amount": 180000,
                    "most_likely_amount": 210000,
                    "best_case_amount": 240000,
                    "notes": "Initech verbal ready",
                    "call_actions": [
                        {
                            "action": "Get Initech legal redlines",
                            "owner_email": "maya@v1.test",
                            "deal_hubspot_id": "q4_open_maya",
                            "due_date": "2026-11-20",
                        }
                    ],
                    "field_insights": [
                        {"tag": "competitor", "note": "Competitor X discounting 15%", "deal_hubspot_id": "q4_open_maya"}
                    ],
                },
            },
        ).structured_content
        assert rep_sub["status"] == "submitted"
        assert rep_sub["call_action_count"] == 1
        assert rep_sub["field_insight_count"] == 1

        # Verify action_id surfaces in call_decisions_ledger
        sf_after_1 = _call(
            rep_maya_srv,
            "run_package",
            {"package": "sales_forecast", "params": {"as_of": "2026-11-18", "period": "FY27 Q4"}, "include_ui": False},
        ).structured_content
        ledger_1 = [
            r
            for r in next(o for o in sf_after_1["outputs"] if o["id"] == "call_decisions_ledger")["rows"]
            if r.get("entry_type") == "call_action"
        ]
        assert len(ledger_1) == 1
        act_a_id = ledger_1[0]["action_id"]
        assert act_a_id.startswith("act_")

        # P1-2: Non-destructive call_actions + field_insights merge & id-based status toggle!
        rep_sub2 = _call(
            rep_maya_srv,
            "manage_forecast",
            {
                "action": "submit",
                "payload": {
                    "node_key": "rep_maya",
                    "fiscal_period": "FY27 Q4",
                    "cycle_key": "2026-W47",
                    "call_actions": [{"action": "Confirm CFO signature date", "owner_email": "maya@v1.test"}],
                    "field_insights": [{"tag": "timing", "note": "Board meets Dec 4"}],
                },
            },
        ).structured_content
        assert rep_sub2["call_action_count"] == 2
        assert rep_sub2["field_insight_count"] == 2

        # Toggle Action A by id only -> preserves text/owner/due_date and keeps Action B intact!
        rep_sub3 = _call(
            rep_maya_srv,
            "manage_forecast",
            {
                "action": "submit",
                "payload": {
                    "node_key": "rep_maya",
                    "fiscal_period": "FY27 Q4",
                    "cycle_key": "2026-W47",
                    "call_actions": [{"id": act_a_id, "status": "done"}],
                },
            },
        ).structured_content
        assert rep_sub3["call_action_count"] == 2
        sf_after_3 = _call(
            rep_maya_srv,
            "run_package",
            {"package": "sales_forecast", "params": {"as_of": "2026-11-18", "period": "FY27 Q4"}, "include_ui": False},
        ).structured_content
        ledger_3 = {
            r["action_id"]: r
            for r in next(o for o in sf_after_3["outputs"] if o["id"] == "call_decisions_ledger")["rows"]
            if r.get("entry_type") == "call_action"
        }
        assert len(ledger_3) == 2
        assert ledger_3[act_a_id]["status"] == "done"
        assert ledger_3[act_a_id]["detail"] == "Get Initech legal redlines"
        assert ledger_3[act_a_id]["due_date"] == "2026-11-20"
        assert {r["detail"] for r in ledger_3.values()} == {
            "Get Initech legal redlines",
            "Confirm CFO signature date",
        }

        # Explicit replace_call_actions=True replaces the list cleanly
        rep_sub4 = _call(
            rep_maya_srv,
            "manage_forecast",
            {
                "action": "submit",
                "payload": {
                    "node_key": "rep_maya",
                    "fiscal_period": "FY27 Q4",
                    "cycle_key": "2026-W47",
                    "replace_call_actions": True,
                    "call_actions": [{"action": "Final closing checklist", "owner_email": "maya@v1.test"}],
                },
            },
        ).structured_content
        assert rep_sub4["call_action_count"] == 1
        assert rep_sub4["field_insight_count"] == 2

        # Rep link_thread succeeds on own node, fails on peer; rep nudge/lock/configure fail closed
        link_ok = _call(
            rep_maya_srv,
            "manage_forecast",
            {
                "action": "link_thread",
                "payload": {
                    "node_key": "rep_maya",
                    "claude_thread_url": "https://claude.ai/chat/22222222-2222-2222-2222-222222222222",
                },
            },
        ).structured_content
        assert link_ok["status"] == "linked"
        with pytest.raises(Exception, match="Access|subtree|nudge|manager|owner"):
            _call(rep_maya_srv, "manage_forecast", {"action": "nudge", "payload": {"target_node_keys": ["rep_maya"], "dry_run": False}})
        with pytest.raises(Exception, match="Access|owner|capability"):
            _call(rep_maya_srv, "manage_forecast", {"action": "lock", "payload": {"cycle_key": "2026-W47", "fiscal_period": "FY27 Q4"}})

        # Owner submits vp_org call for Week 2026-W47, then locks via 2-step confirmation (P0-1)
        _call(
            owner_srv,
            "manage_forecast",
            {
                "action": "submit",
                "payload": {
                    "node_key": "vp_org",
                    "fiscal_period": "FY27 Q4",
                    "cycle_key": "2026-W47",
                    "commit_amount": 250000,
                    "most_likely_amount": 310000,
                    "best_case_amount": 360000,
                },
            },
        )
        lock_p1 = _call(
            owner_srv,
            "manage_forecast",
            {"action": "lock", "payload": {"fiscal_period": "FY27 Q4", "cycle_key": "2026-W47"}},
        ).structured_content
        assert lock_p1["status"] == "confirmation_required"
        assert lock_p1["requires_confirmation"] is True

        lock_p2 = _call(
            owner_srv,
            "manage_forecast",
            {
                "action": "lock",
                "payload": {"fiscal_period": "FY27 Q4", "cycle_key": "2026-W47"},
                "confirmation_token": lock_p1["confirmation_token"],
            },
        ).structured_content
        assert lock_p2["status"] == "locked"

        # P0-2 + P1-1: Automatic post-lock week rollover on Week N+1 (2026-11-25 -> 2026-W48 open!)
        next_wk = _call(
            owner_srv,
            "run_package",
            {"package": "sales_forecast", "params": {"as_of": "2026-11-25", "period": "FY27 Q4"}, "include_ui": False},
        ).structured_content
        next_brief = next(o for o in next_wk["outputs"] if o["id"] == "call_brief")["rows"][0]
        assert next_brief["cycle_status"] == "open"
        assert next_brief["cycle_key"] == "2026-W48"
        assert "FY27 Q4" in [p["period"] for p in next_wk["diagnostics"]["available_periods"]]
        avail_keys = [c["cycle_key"] for c in next_wk["diagnostics"]["available_cycles"]]
        assert "2026-W47" in avail_keys
        assert "2026-W48" in avail_keys
        # Prior locked cycle is preserved as the baseline for WoW comparison
        w47_meta = next(c for c in next_wk["diagnostics"]["available_cycles"] if c["cycle_key"] == "2026-W47")
        assert w47_meta["status"] == "locked"

        # P1-1: Explicit cycle_key selector views the locked historical Week 2026-W47 cleanly
        hist_wk = _call(
            owner_srv,
            "run_package",
            {
                "package": "sales_forecast",
                "params": {"as_of": "2026-11-25", "period": "FY27 Q4", "cycle_key": "2026-W47"},
                "include_ui": False,
            },
        ).structured_content
        hist_brief = next(o for o in hist_wk["outputs"] if o["id"] == "call_brief")["rows"][0]
        assert hist_brief["cycle_key"] == "2026-W47"
        assert hist_brief["cycle_status"] == "locked"
        assert hist_brief["human_call"] == 310000.0
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("UPDATE public.forecast_programs SET is_active = false WHERE team_id = %s", (team_id,))
        pool.close()


# ── P0-3: Automated Cadence Worker as Least-Privilege `forkops_worker` ───────


def test_p0_3_cadence_worker_least_privilege_rls_and_polling_loop(pg_database_url: str):
    team_id = uuid4()
    other_team_id = uuid4()
    sent_payloads: list[dict] = []

    def _mock_resend(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": f"re_cad_{len(sent_payloads)}"})

    # Seed workspace + configured program as migrator/owner
    with connect_postgres(pg_database_url, autocommit=False, row_factory=dict_row) as admin_conn:
        _seed_workspace(admin_conn, team_id, name="Cadence Worker Co")
        _seed_workspace(admin_conn, other_team_id, name="Other Tenant Co")
        prog_id = uuid4()
        admin_conn.execute(
            """
            INSERT INTO public.forecast_programs
              (team_id, program_id, slug, title, pipeline_id, cadence, final_due_weekday,
               final_due_time_local, timezone, default_layer_offset_hours, business_days_only)
            VALUES (%s, %s, 'default', 'Weekly Forecast', 'default', 'weekly', 2, '17:00', 'America/Chicago', 24, true)
            """,
            (team_id, prog_id),
        )
        vp_id = uuid4()
        rep_id = uuid4()
        admin_conn.execute(
            """
            INSERT INTO public.forecast_hierarchy_nodes
              (team_id, program_id, node_id, node_key, parent_node_id, layer_depth, layer_label,
               node_type, display_name, owner_email, is_active)
            VALUES
              (%s, %s, %s, 'vp_org', NULL, 0, 'VP', 'rollup', 'Dana Voss', 'vp@v1.test', true),
              (%s, %s, %s, 'rep_maya', %s, 1, 'AE', 'rep', 'Maya Chen', 'maya@v1.test', true)
            """,
            (team_id, prog_id, vp_id, team_id, prog_id, rep_id, vp_id),
        )
        admin_conn.commit()

    # Execute run_forecast_cadence_pass strictly under `forkops_worker` (NOBYPASSRLS + FORCE RLS)!
    # Wednesday 2026-11-18 19:00 America/Chicago (Thursday 01:00 UTC) -> both rep & VP past deadline -> overdue!
    overdue_now = datetime(2026, 11, 19, 1, 0, tzinfo=UTC)
    env = {
        "RESEND_API_KEY": "re_worker_key",
        "FORKOPS_EMAIL_FROM": "forecast@v1.test",
        "FORKOPS_ALLOWED_EMAIL_DOMAINS": "v1.test",
    }
    try:
        with connect_postgres(pg_database_url, autocommit=True, row_factory=dict_row) as worker_conn:
            worker_conn.execute("SET ROLE forkops_worker")
            try:
                res1 = run_forecast_cadence_pass(
                    worker_conn,
                    team_id=team_id,
                    now=overdue_now,
                    environ=env,
                    transport=httpx.MockTransport(_mock_resend),
                )
                assert res1["programs_checked"] == 1
                assert res1["cycles_opened"] == 1
                assert res1["queued"] == 2
                assert res1["sent"] == 2
                assert res1["failed"] == 0
                assert {p["to"][0] for p in sent_payloads} == {"maya@v1.test", "vp@v1.test"}

                # Idempotent re-run sends zero duplicates
                res2 = run_forecast_cadence_pass(
                    worker_conn,
                    team_id=team_id,
                    now=overdue_now + timedelta(minutes=15),
                    environ=env,
                    transport=httpx.MockTransport(_mock_resend),
                )
                assert res2["programs_checked"] == 1
                assert res2["cycles_opened"] == 0
                assert res2["queued"] == 0
                assert res2["sent"] == 0

                # Tenant isolation: querying with other_team_id sees 0 programs from team_id
                res_other = run_forecast_cadence_pass(
                    worker_conn,
                    team_id=other_team_id,
                    now=overdue_now,
                    environ=env,
                    transport=httpx.MockTransport(_mock_resend),
                )
                assert res_other["programs_checked"] == 0

                # Least-privilege enforcement (0008): forkops_worker CANNOT UPDATE forecast_cycles or DELETE ledger!
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with worker_conn.transaction():
                        worker_conn.execute(f"SET LOCAL forkops.team_id = '{team_id}'")
                        worker_conn.execute(
                            "UPDATE public.forecast_cycles SET status = 'locked' WHERE team_id = %s",
                            (team_id,),
                        )
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with worker_conn.transaction():
                        worker_conn.execute(f"SET LOCAL forkops.team_id = '{team_id}'")
                        worker_conn.execute(
                            "DELETE FROM public.forecast_notifications_ledger WHERE team_id = %s",
                            (team_id,),
                        )
            finally:
                worker_conn.execute("RESET ROLE")
    finally:
        with connect_postgres(pg_database_url, autocommit=True, row_factory=dict_row) as cleanup_conn:
            cleanup_conn.execute(
                "UPDATE public.forecast_programs SET is_active = false WHERE team_id IN (%s, %s)",
                (team_id, other_team_id),
            )

    # Verify polling loop throttling + error isolation from CRM sync
    sync_calls = 0
    cadence_calls = 0
    now_clock = [1000.0]

    def _sync_stub(**kwargs):
        nonlocal sync_calls
        sync_calls += 1

    def _cadence_flaky(**kwargs):
        nonlocal cadence_calls
        cadence_calls += 1
        if cadence_calls == 1:
            raise RuntimeError("transient resend outage")

    def _sleep_advance(sec: float) -> None:
        now_clock[0] += sec

    health = WorkerHealthState()
    run_polling_loop(
        database_url="postgresql://unused",
        team_id=team_id,
        interval_seconds=300,
        sync_fn=_sync_stub,
        cadence_fn=_cadence_flaky,
        cadence_interval_seconds=900.0,
        run_cadence=True,
        sleep_fn=_sleep_advance,
        clock_fn=lambda: now_clock[0],
        health_state=health,
        max_cycles=4,
    )
    assert sync_calls == 4
    # Cycles at t=1000 (cadence #1, raises), t=1300 (throttled), t=1600 (throttled), t=1900 (cadence #2)
    assert cadence_calls == 2
    snap = health.snapshot()
    assert snap["cycles_completed"] == 4
    assert snap["consecutive_failures"] == 0


# ── P0-4: Day-1 Unconfigured Auto-Bootstrap on Owner Submit ──────────────────


def test_p0_4_day1_unconfigured_owner_auto_bootstrap_and_non_owner_guard(pg_database_url: str):
    pool = ConnectionPool(pg_database_url, max_size=4)
    team_id = uuid4()
    try:
        with pool.transaction(read_only=False) as conn:
            _seed_workspace(conn, team_id, name="Day One Co")

        owner_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="owner", actor_email="vp@v1.test", pool=pool
            )
        )
        member_srv = create_server(
            auth_provider=LocalSingleTenantAuthProvider(
                team_id=team_id, actor_role="member", actor_email="maya@v1.test", pool=pool
            )
        )

        # Before setup: workspace runs in auto_derived mode
        pre = _call(
            owner_srv,
            "run_package",
            {"package": "sales_forecast", "params": {"as_of": "2026-11-18"}, "include_ui": False},
        ).structured_content
        assert pre["diagnostics"]["hierarchy_mode"] == "auto_derived"
        assert pre["diagnostics"]["can_write"] is True
        assert pre["diagnostics"]["program_setup"] is not None

        # Non-owner cannot auto-bootstrap a missing program
        with pytest.raises(Exception, match="configure|program|owner|No forecast"):
            _call(
                member_srv,
                "manage_forecast",
                {
                    "action": "submit",
                    "payload": {"node_key": "all_sales", "most_likely_amount": 320000, "fiscal_period": "FY27 Q4"},
                },
            )

        # Owner submitting on Day-1 auto-bootstraps the default 2-layer program & persists cleanly
        sub = _call(
            owner_srv,
            "manage_forecast",
            {
                "action": "submit",
                "payload": {
                    "node_key": "all_sales",
                    "most_likely_amount": 320000,
                    "commit_amount": 260000,
                    "best_case_amount": 380000,
                    "fiscal_period": "FY27 Q4",
                    "notes": "Day-1 executive call",
                },
            },
        ).structured_content
        assert sub["status"] == "submitted"
        assert sub["node_key"] == "all_sales"

        # Subsequent run is now backed by the persisted configured program!
        post = _call(
            owner_srv,
            "run_package",
            {"package": "sales_forecast", "params": {"as_of": "2026-11-18"}, "include_ui": False},
        ).structured_content
        assert post["diagnostics"]["hierarchy_mode"] == "configured"
        post_brief = next(o for o in post["outputs"] if o["id"] == "call_brief")["rows"][0]
        assert post_brief["human_call"] == 320000.0
    finally:
        with pool.transaction(read_only=False) as conn:
            conn.execute("UPDATE public.forecast_programs SET is_active = false WHERE team_id = %s", (team_id,))
        pool.close()


# ── P1-3: Adaptive SMB Deal Floor ────────────────────────────────────────────


def test_p1_3_adaptive_smb_deal_floor_and_docket_visibility(pg_conn):
    # 1. Pure unit math: SMB ($8K median -> $4K floor), Enterprise ($120K median -> $25K cap), explicit override
    smb_deals = [{"amount": Decimal("6000")}, {"amount": Decimal("8000")}, {"amount": Decimal("10000")}]
    ent_deals = [{"amount": Decimal("100000")}, {"amount": Decimal("120000")}, {"amount": Decimal("150000")}]
    assert resolve_adaptive_deal_floor(smb_deals, None) == Decimal("4000")
    assert resolve_adaptive_deal_floor(ent_deals, None) == Decimal("25000")
    assert resolve_adaptive_deal_floor(smb_deals, 15000) == Decimal("15000")

    # 2. End-to-end SMB workspace: $6K stalled commit deal appears on deal_inspection_docket with default config!
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="SMB Co", timezone="America/Chicago")
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    store.set_state("hubspot.portal_id", "9400500", observed_at=now)
    store.set_state("hubspot.pipeline_id", "default", observed_at=now)
    store.upsert_many(
        "reps",
        ("email",),
        [{"hubspot_owner_id": "o_smb", "name": "Lee SMB", "email": "lee@smb.test", "synced_at": now}],
    )
    smb_rows = [
        # 6 historical closed deals ($7K-$9K)
        *[
            {
                "hubspot_id": f"smb_h_{i}",
                "dealname": f"SMB Hist {i}",
                "amount": Decimal("8000"),
                "dealstage": "Closed won" if i < 4 else "Closed lost",
                "pipeline_id": "default",
                "owner_id": "o_smb",
                "owner_email": "lee@smb.test",
                "createdate": datetime(2026, 8, 1 + i, 12, 0, tzinfo=UTC),
                "closedate": datetime(2026, 9, 10 + i, 12, 0, tzinfo=UTC),
                "synced_at": now,
            }
            for i in range(6)
        ],
        # 3 open deals ($6K, $8K, $10K -> median $8K -> adaptive floor $4K)
        {
            "hubspot_id": "smb_open_6k",
            "dealname": "Corner Bakery Annual",
            "amount": Decimal("6000"),
            "dealstage": "Negotiation",
            "pipeline_id": "default",
            "owner_id": "o_smb",
            "owner_email": "lee@smb.test",
            "forecast_category": "commit",
            "createdate": datetime(2026, 9, 1, 12, 0, tzinfo=UTC),
            "closedate": datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
            "synced_at": now,
        },
        {
            "hubspot_id": "smb_open_8k",
            "dealname": "Metro Gym Suite",
            "amount": Decimal("8000"),
            "dealstage": "Proposal",
            "pipeline_id": "default",
            "owner_id": "o_smb",
            "owner_email": "lee@smb.test",
            "forecast_category": "most_likely",
            "createdate": datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
            "closedate": datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            "synced_at": now,
        },
        {
            "hubspot_id": "smb_open_10k",
            "dealname": "Oak Clinic Pro",
            "amount": Decimal("10000"),
            "dealstage": "Negotiation",
            "pipeline_id": "default",
            "owner_id": "o_smb",
            "owner_email": "lee@smb.test",
            "forecast_category": "commit",
            "createdate": datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
            "closedate": datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            "synced_at": now,
        },
    ]
    store.upsert_many("deals", ("hubspot_id",), smb_rows)

    reader = Reader(pg_conn, team_id)
    res = compute_sales_forecast(reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    docket = next(o for o in res["outputs"] if o["id"] == "deal_inspection_docket")["rows"]
    assert any(r["hubspot_id"] == "smb_open_6k" for r in docket)


# ── P1-5: Bitemporal `deal_versions_as_of` What-Moved Bridge ─────────────────


def test_p1_5_bitemporal_movement_bridge_captures_deleted_open_deal(pg_conn):
    team_id = uuid4()
    _seed_workspace(pg_conn, team_id, name="Bitemporal Move Co")

    # Seed bitemporal deal_versions covering prior week (2026-11-11) through current (2026-11-18):
    #   - q4_open_maya ($140K): open at both 2026-11-11 and 2026-11-18
    #   - q4_deleted_midweek ($75K): open at 2026-11-11, DELETED on 2026-11-15 (absent from public.deals!)
    pg_conn.execute(
        """
        INSERT INTO public.deal_versions
          (team_id, external_id, dealname, amount, dealstage, pipeline_id, owner_id, owner_email,
           createdate, closedate, is_deleted, valid_from, valid_to, basis)
        VALUES
          (%s, 'q4_open_maya', 'Initech Platform', 140000, 'Negotiation', 'default', 'o_maya', 'maya@v1.test',
           '2026-10-05T12:00:00Z', '2026-12-18T12:00:00Z', false,
           '2026-11-01T00:00:00Z', NULL, 'live'),
          (%s, 'q4_open_sam', 'Globex Annual', 110000, 'Proposal', 'default', 'o_sam', 'sam@v1.test',
           '2026-10-08T12:00:00Z', '2026-12-22T12:00:00Z', false,
           '2026-11-01T00:00:00Z', NULL, 'live'),
          (%s, 'q4_deleted_midweek', 'Ghost Deal Deleted', 75000, 'Proposal', 'default', 'o_maya', 'maya@v1.test',
           '2026-10-02T12:00:00Z', '2026-12-15T12:00:00Z', false,
           '2026-11-01T00:00:00Z', '2026-11-15T12:00:00Z', 'live'),
          (%s, 'q4_deleted_midweek', 'Ghost Deal Deleted', 75000, 'Proposal', 'default', 'o_maya', 'maya@v1.test',
           '2026-10-02T12:00:00Z', '2026-12-15T12:00:00Z', true,
           '2026-11-15T12:00:00Z', NULL, 'live')
        """,
        (team_id, team_id, team_id, team_id),
    )

    reader = Reader(pg_conn, team_id)
    res = compute_sales_forecast(reader, params={"period": "FY27 Q4"}, as_of="2026-11-18")
    mv_win = res["diagnostics"]["movement_window"]
    assert mv_win["basis"] == "deal_timeline"
    bridge = next(o for o in res["outputs"] if o["id"] == "call_movement_summary")["rows"]
    start_row = bridge[0]
    end_row = bridge[-1]
    # Start open pipe at 2026-11-11 = $140K + $110K + $75K = $325K; End open pipe at 2026-11-18 = $250K (delta = -$75K)
    assert start_row["amount"] == 325000.0
    assert end_row["amount"] == 250000.0
    assert any(r.get("amount") == -75000.0 for r in bridge[1:-1])
