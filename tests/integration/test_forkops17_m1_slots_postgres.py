"""Live PostgreSQL 16+ integration tests for ForkOps 17 M1 SQL Slots, Gate 2, and §9 Parity."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from fixtures.fairharbor.section9_reshape import MEMBERS, seed_section9_workspace

from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.mcp.executor import execute_package
from forkops_core.packages import (
    PackageStore,
    SlotBinding,
    SlotValidationError,
    compile_and_verify,
    execute_slot_queries,
    get_base_engine,
)
from forkops_core.packages.slots import SALES_ANALYTICS_SLOT_CONTRACTS, SALES_FORECAST_SLOT_CONTRACTS
from forkops_core.protocols import ActorContext


def test_live_pg_slot_gate2_validation_and_row_scope_isolation(pg_database_url: str):
    team_id = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        with pool.transaction(read_only=False) as wconn:
            seed_section9_workspace(wconn, team_id)

        owner_actor = ActorContext(
            team_id=team_id,
            actor_role="owner",
            actor_email="owner@fairharbor.example",
            actor_user_id=uuid4(),
        )

        # 1. Valid SQL slots pass Gate 1 + Gate 2 live Postgres dry-run as forkops_package_reader
        valid_spec = {
            "schema_version": 2,
            "title": "Forecast With Valid SQL Slots",
            "summary": "Tests Gate 2 slot column/type/bounds dry-run.",
            "extends": "sales_forecast@v1",
            "queries": {
                "open_scope": {
                    "sql": "SELECT hubspot_id FROM forkops_query.v_deals WHERE is_open",
                },
                "custom_wp": {
                    "sql": (
                        "SELECT hubspot_id, 0.55::numeric AS win_probability, 'Stage override'::text AS reason "
                        "FROM forkops_query.v_deals WHERE is_open"
                    ),
                },
            },
            "slots": {
                "scope": "open_scope",
                "win_probability": "custom_wp",
            },
        }
        with pool.transaction(read_only=True) as rconn:
            owner_reader = Reader(rconn, team_id, actor=owner_actor)
            report = compile_and_verify(valid_spec, reader=owner_reader)
            assert report.ok is True, report.diagnostics

            # 2. Gate 2 rejects wrong column name in SQL slot at compile time
            bad_col_spec = {
                **valid_spec,
                "queries": {
                    **valid_spec["queries"],
                    "custom_wp": {
                        "sql": "SELECT hubspot_id, 0.55::numeric AS wrong_col FROM forkops_query.v_deals WHERE is_open",
                    },
                },
            }
            bad_col_report = compile_and_verify(bad_col_spec, reader=owner_reader)
            assert bad_col_report.ok is False
            assert any(d.gate == 2 and d.code == "slot_contract_violation" for d in bad_col_report.diagnostics)

            # 3. Gate 2 rejects out-of-bounds value (win_probability > 1.0) at compile time
            bad_bounds_spec = {
                **valid_spec,
                "queries": {
                    **valid_spec["queries"],
                    "custom_wp": {
                        "sql": "SELECT hubspot_id, 1.50::numeric AS win_probability FROM forkops_query.v_deals WHERE is_open",
                    },
                },
            }
            bad_bounds_report = compile_and_verify(bad_bounds_spec, reader=owner_reader)
            assert bad_bounds_report.ok is False
            assert any(d.gate == 2 and d.code == "slot_contract_violation" for d in bad_bounds_report.diagnostics)

            # 4. Runtime `execute_slot_queries` runs strictly read-only with Viewer `row_scope` isolation!
            bindings = [
                SlotBinding(slot_name="scope", query_ref="open_scope", source_path="slots.scope"),
                SlotBinding(slot_name="win_probability", query_ref="custom_wp", source_path="slots.win_probability"),
            ]
            owner_results = execute_slot_queries(
                owner_reader,
                bindings=bindings,
                queries=valid_spec["queries"],
                slot_contracts=SALES_FORECAST_SLOT_CONTRACTS,
            )
            assert len(owner_results["scope"].rows) > 0
            assert owner_results["win_probability"].rows[0]["win_probability"] == Decimal("0.55")
            assert owner_results["scope"].sql == valid_spec["queries"]["open_scope"]["sql"]
            assert owner_results["win_probability"].sql == valid_spec["queries"]["custom_wp"]["sql"]

            maya_viewer = Reader(
                rconn,
                team_id,
                actor=ActorContext(
                    team_id=team_id,
                    actor_role="viewer",
                    actor_email=MEMBERS[0],
                    row_scope={"owner_email": MEMBERS[0]},
                ),
            )
            maya_results = execute_slot_queries(
                maya_viewer,
                bindings=bindings,
                queries=valid_spec["queries"],
                slot_contracts=SALES_FORECAST_SLOT_CONTRACTS,
                row_scope={"owner_email": MEMBERS[0]},
            )
            maya_ids = {r["hubspot_id"] for r in maya_results["scope"].rows}
            owner_ids = {r["hubspot_id"] for r in owner_results["scope"].rows}
            assert maya_ids < owner_ids

            sam_ids = {
                str(r["hubspot_id"])
                for r in rconn.execute(
                    "SELECT hubspot_id FROM public.deals WHERE team_id = %s AND lower(owner_email) = %s",
                    (team_id, MEMBERS[1]),
                ).fetchall()
            }
            assert maya_ids.isdisjoint(sam_ids)
    finally:
        pool.close()


def test_live_pg_sales_analytics_slots_vs_legacy_hooks_exact_parity_and_section9_pins(pg_database_url: str):
    team_id = uuid4()
    empty_team = uuid4()
    pool = ConnectionPool(pg_database_url)
    try:
        owner_actor = ActorContext(
            team_id=team_id,
            actor_role="owner",
            actor_email="owner@fairharbor.example",
            actor_user_id=uuid4(),
        )
        shared_queries = {
            "maya_deals": {
                "sql": "SELECT hubspot_id FROM forkops_query.v_deals WHERE lower(owner_email) = 'maya@fairharbor.example'",
            },
            "backloaded_curve": {
                "sql": (
                    "SELECT 1 AS month_index, 20::numeric AS weight "
                    "UNION ALL SELECT 2, 30::numeric "
                    "UNION ALL SELECT 3, 50::numeric"
                ),
            },
            "custom_weights": {
                "sql": "SELECT stage_id, stage_label, 0.65::numeric AS weight FROM forkops_query.v_pipeline_stages WHERE stage_class = 'open'",
            },
        }
        slots_fork_spec = {
            "schema_version": 2,
            "title": "Sales Analytics Slots Fork",
            "summary": "Uses new ForkOps 17 slots syntax.",
            "extends": "sales_analytics@v1",
            "queries": shared_queries,
            "slots": {
                "deal_scope": "maya_deals",
                "pacing_curve": "backloaded_curve",
                "stage_weights": "custom_weights",
            },
        }
        legacy_fork_spec = {
            "schema_version": 2,
            "title": "Sales Analytics Legacy Hooks Fork",
            "summary": "Uses legacy config_hooks syntax.",
            "extends": "sales_analytics@v1",
            "queries": shared_queries,
            "config": {
                "scope": {"deal_filter_query": "maya_deals"},
                "pacing": {"curve": {"type": "sql_query", "query_ref": "backloaded_curve"}},
                "coverage": {"stage_weights_query": "custom_weights"},
            },
        }

        with pool.transaction(read_only=False) as wconn:
            seed_section9_workspace(wconn, team_id)
            Store(wconn, empty_team).ensure_workspace(name="Empty Slot Co")
            w_reader = Reader(wconn, team_id, actor=owner_actor)
            rep_slots = compile_and_verify(slots_fork_spec, reader=w_reader)
            rep_legacy = compile_and_verify(legacy_fork_spec, reader=w_reader)
            assert rep_slots.ok is True, rep_slots.diagnostics
            assert rep_legacy.ok is True, rep_legacy.diagnostics

            pstore = PackageStore(wconn, team_id)
            pstore.save_version(
                name="sa_slots_fork",
                definition=rep_slots.validated_spec,
                definition_yaml="schema_version: 2\n",
                note="slots fork",
                created_by="owner@fairharbor.example",
            )
            pstore.save_version(
                name="sa_legacy_fork",
                definition=rep_legacy.validated_spec,
                definition_yaml="schema_version: 2\n",
                note="legacy fork",
                created_by="owner@fairharbor.example",
            )

        with pool.transaction(read_only=True) as rconn:
            owner_reader = Reader(rconn, team_id, actor=owner_actor)

            # 1. Verify unified PackageRegistry `sales_analytics` preserves ForkOps 07 §9 golden team quota $1,250,000
            sa_eng = get_base_engine("sales_analytics")
            assert sa_eng is not None
            sa_direct = sa_eng.compute_fn(owner_reader, as_of="2026-11-18", params={"period": "FY27 Q4"})
            assert sa_direct["sections"]["quota_pacing"]["team"]["quota_total"] == Decimal(1_250_000)

            exec_res = execute_package(
                owner_reader,
                package="sales_analytics",
                params={"period": "FY27 Q4", "as_of": "2026-11-18"},
                include_ui=False,
            )
            qp_out = next(o for o in exec_res["structured_content"]["outputs"] if o["id"] == "quota_pacing")
            assert qp_out["data"]["team"]["quota_total"] == 1_250_000.0

            # 2. Fork A (new `slots:`) vs Fork B (legacy `config_hooks`) produce IDENTICAL outputs!
            out_slots = execute_package(
                owner_reader,
                package="sa_slots_fork",
                params={"period": "FY27 Q4", "as_of": "2026-11-18"},
                include_ui=False,
            )["structured_content"]["outputs"]
            out_legacy = execute_package(
                owner_reader,
                package="sa_legacy_fork",
                params={"period": "FY27 Q4", "as_of": "2026-11-18"},
                include_ui=False,
            )["structured_content"]["outputs"]

            assert out_slots == out_legacy

            www_slots = next(o for o in out_slots if o["id"] == "where_we_win")["data"]
            www_full = next(o for o in exec_res["structured_content"]["outputs"] if o["id"] == "where_we_win")["data"]
            assert www_slots["overall"]["won_amount"] < www_full["overall"]["won_amount"]

            # 3. Empty fail-closed slot raises SlotValidationError against live Postgres
            empty_reader = Reader(rconn, empty_team)
            strict_contracts = {
                "deal_scope": SALES_ANALYTICS_SLOT_CONTRACTS["deal_scope"].__class__(
                    slot_name="deal_scope",
                    required_columns=SALES_ANALYTICS_SLOT_CONTRACTS["deal_scope"].required_columns,
                    fallback_behavior="fail_closed",
                )
            }
            with pytest.raises(SlotValidationError, match="fail_closed"):
                execute_slot_queries(
                    empty_reader,
                    bindings=[SlotBinding(slot_name="deal_scope", query_ref="maya_deals", source_path="slots.deal_scope")],
                    queries=shared_queries,
                    slot_contracts=strict_contracts,
                )
    finally:
        pool.close()
