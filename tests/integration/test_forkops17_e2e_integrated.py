"""End-to-end live PostgreSQL 16+ integration test for ForkOps 17 M1 + SQL 0009/0010 + M2 + M3.

Proves the complete integrated stack works seamlessly together:
  1. Versioned Workspace Rulebook (`0010` `workspace_rulebook_versions` + `shared_rules`)
  2. Forked `sales_forecast@v1` with sparse `overrides` JSONB, lossless `rules.yaml`
     (`partner_boost`, `commit_gate`, `whale_cap`), and `slots.win_probability` querying
     bitemporal `forkops_query.v_deals_as_of` (`0009`)
  3. Full `execute_package` run:
     - Single application of Workspace Rulebook `shared_rules` (zero double-application)
     - Per-deal `calculation_trace` across `amount`, `forecast_category`, and `win_probability`
     - Owner Diagnostics SQL preview vs. strict Viewer raw-SQL redaction + `row_scope` isolation
     - Valid point-in-time `v_deals_as_of` backtest (`status == "ok"`, `basis == "v_deals_as_of"`)
     - Populated `public.package_runs` lineage (`rulebook_version`, `parent_package_version`,
       `applied_rules_digest`, `rule_impacts`)
     - Headless structured payload strictly under 120 KB (`HEADLESS_MAX_BYTES`)
  4. `sales_analytics@v1` ForkOps 07 §9 golden parity on live Postgres.
"""

from __future__ import annotations

import base64
import gzip
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fixtures.fairharbor.section9_reshape import MEMBERS, PIPELINE, seed_section9_workspace

from forkops_core.db.pool import ConnectionPool
from forkops_core.db.reader import Reader
from forkops_core.mcp.executor import HEADLESS_MAX_BYTES, execute_package, get_recorded_run
from forkops_core.mcp.forecast_service import configure_forecast_program, submit_forecast
from forkops_core.mcp.harness import fork_package, patch_package
from forkops_core.mcp.semantic_service import (
    get_rulebook_version,
    list_rulebook_versions,
    save_workspace_profile,
)
from forkops_core.packages import (
    PackageAccessStore,
    PackageStore,
    dir_to_spec,
    get_base_engine,
    spec_to_dir,
)
from forkops_core.protocols.auth import ActorContext

AS_OF_STR = "2026-11-18"
AS_OF_DT = datetime(2026, 11, 18, 16, 0, tzinfo=UTC)


def _seed_bitemporal_deal_versions(conn, team_id) -> None:
    """Populate `public.deal_versions` from `public.deals` so `v_deals_as_of` serves historical checkpoints."""
    conn.execute("DELETE FROM public.deal_versions WHERE team_id = %s", (team_id,))
    deals = conn.execute(
        """
        SELECT hubspot_id, dealname, amount, dealstage_id, dealstage,
               pipeline_id, closedate, createdate, owner_id, owner_email, dealtype,
               forecast_category, segment, revenue_fields, primary_company_id, is_fixture
        FROM public.deals
        WHERE team_id = %s
        """,
        (team_id,),
    ).fetchall()
    for d in deals:
        created = d["createdate"] or datetime(2025, 11, 1, 12, 0, tzinfo=UTC)
        closedate = d["closedate"]
        stage = str(d["dealstage"] or "")
        is_closed = stage in {"Closed won", "Closed lost"}
        rev_json = json.dumps(d["revenue_fields"] or {})
        if is_closed and closedate is not None and closedate > created:
            # Open prior to close date, then closed from close date onward (accurate point-in-time history).
            conn.execute(
                """
                INSERT INTO public.deal_versions (
                  team_id, source_system, external_id, valid_from, valid_to,
                  dealname, pipeline_id, dealstage_id, dealstage,
                  amount, calibrated_amount, closedate, createdate,
                  owner_id, owner_email, dealtype, forecast_category, segment,
                  primary_company_id, revenue_fields, is_fixture, is_deleted, basis
                )
                VALUES (
                  %s, 'hubspot', %s, %s, %s,
                  %s, %s, '3', 'Negotiation',
                  %s, %s, %s, %s,
                  %s, %s, %s, 'commit', %s,
                  %s, %s::jsonb, %s, false, 'live'
                )
                """,
                (
                    team_id,
                    d["hubspot_id"],
                    created,
                    closedate,
                    d["dealname"],
                    d["pipeline_id"],
                    d["amount"],
                    d["amount"],
                    closedate,
                    created,
                    d["owner_id"],
                    d["owner_email"],
                    d["dealtype"],
                    d["segment"],
                    d["primary_company_id"],
                    rev_json,
                    bool(d["is_fixture"]),
                ),
            )
            conn.execute(
                """
                INSERT INTO public.deal_versions (
                  team_id, source_system, external_id, valid_from, valid_to,
                  dealname, pipeline_id, dealstage_id, dealstage,
                  amount, calibrated_amount, closedate, createdate,
                  owner_id, owner_email, dealtype, forecast_category, segment,
                  primary_company_id, revenue_fields, is_fixture, is_deleted, basis
                )
                VALUES (
                  %s, 'hubspot', %s, %s, NULL,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s, %s,
                  %s, %s::jsonb, %s, false, 'live'
                )
                """,
                (
                    team_id,
                    d["hubspot_id"],
                    closedate,
                    d["dealname"],
                    d["pipeline_id"],
                    d["dealstage_id"],
                    d["dealstage"],
                    d["amount"],
                    d["amount"],
                    closedate,
                    created,
                    d["owner_id"],
                    d["owner_email"],
                    d["dealtype"],
                    d["forecast_category"],
                    d["segment"],
                    d["primary_company_id"],
                    rev_json,
                    bool(d["is_fixture"]),
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO public.deal_versions (
                  team_id, source_system, external_id, valid_from, valid_to,
                  dealname, pipeline_id, dealstage_id, dealstage,
                  amount, calibrated_amount, closedate, createdate,
                  owner_id, owner_email, dealtype, forecast_category, segment,
                  primary_company_id, revenue_fields, is_fixture, is_deleted, basis
                )
                VALUES (
                  %s, 'hubspot', %s, %s, NULL,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s,
                  %s, %s, %s, %s, %s,
                  %s, %s::jsonb, %s, false, 'live'
                )
                """,
                (
                    team_id,
                    d["hubspot_id"],
                    created,
                    d["dealname"],
                    d["pipeline_id"],
                    d["dealstage_id"],
                    d["dealstage"],
                    d["amount"],
                    d["amount"],
                    closedate,
                    created,
                    d["owner_id"],
                    d["owner_email"],
                    d["dealtype"],
                    d["forecast_category"],
                    d["segment"],
                    d["primary_company_id"],
                    rev_json,
                    bool(d["is_fixture"]),
                ),
            )


def test_forkops17_m1_m2_m3_e2e_integrated_live_postgres(pg_database_url: str, tmp_path: Path):
    team_id = uuid4()
    golden_team_id = uuid4()
    owner_uid = uuid4()
    viewer_uid = uuid4()
    pool = ConnectionPool(pg_database_url)

    owner_actor = ActorContext(
        team_id=team_id,
        actor_role="owner",
        actor_email="owner@fairharbor.example",
        actor_user_id=owner_uid,
    )
    maya_viewer_actor = ActorContext(
        team_id=team_id,
        actor_role="viewer",
        actor_email=MEMBERS[0],
        actor_user_id=viewer_uid,
        row_scope={"owner_email": MEMBERS[0]},
    )

    try:
        # 1. Seed workspace + deterministic open FY27 Q4 test deals + bitemporal deal_versions + hierarchy
        with pool.transaction(read_only=False) as wconn:
            seed_section9_workspace(wconn, team_id)
            seed_section9_workspace(wconn, golden_team_id)

            # Insert 4 deterministic FY27 Q4 open deals exercising every Rulebook/Rule/Slot path:
            # - e2e_multiyear: $100,000 multi_year -> Rulebook shared_rule (0.5x) MUST apply ONCE -> $50,000
            # - e2e_whale: $220,000 enterprise -> whale_cap caps amount -> $150,000
            # - e2e_partner: $90,000 Negotiation partner -> v_deals_as_of slot (0.72) + partner_boost (+0.08) -> 0.80
            # - e2e_commit_gate: $80,000 Proposal in commit -> commit_gate downgrades forecast_category -> most_likely
            wconn.execute(
                """
                INSERT INTO public.deals (
                  team_id, hubspot_id, dealname, amount,
                  dealstage_id, dealstage, pipeline_id, closedate, createdate,
                  owner_id, owner_email, dealtype, forecast_category, segment,
                  revenue_fields, custom_fields, is_seed, is_fixture
                )
                VALUES
                  (%s, '990101', 'MultiYear ARR Co', 100000, '3', 'Negotiation', %s,
                   '2026-12-18T12:00:00Z', '2026-10-05T12:00:00Z', '1001', %s,
                   'multi_year', 'most_likely', 'Enterprise',
                   '{"original_source": "inbound"}'::jsonb, '{"hs_analytics_source": "inbound"}'::jsonb,
                   true, false),
                  (%s, '990102', 'Whale Megadeal Corp', 220000, '3', 'Negotiation', %s,
                   '2026-12-20T12:00:00Z', '2026-10-06T12:00:00Z', '1001', %s,
                   'newbusiness', 'commit', 'Enterprise',
                   '{"original_source": "outbound"}'::jsonb, '{"hs_analytics_source": "outbound"}'::jsonb,
                   true, false),
                  (%s, '990103', 'Partner Boost Inc', 90000, '3', 'Negotiation', %s,
                   '2026-12-15T12:00:00Z', '2026-10-08T12:00:00Z', '1001', %s,
                   'newbusiness', 'commit', 'Mid-Market',
                   '{"original_source": "partner"}'::jsonb, '{"hs_analytics_source": "partner"}'::jsonb,
                   true, false),
                  (%s, '990104', 'Early Commit Gate LLC', 80000, '2', 'Proposal', %s,
                   '2026-12-22T12:00:00Z', '2026-10-10T12:00:00Z', '1002', %s,
                   'newbusiness', 'commit', 'Mid-Market',
                   '{"original_source": "inbound"}'::jsonb, '{"hs_analytics_source": "inbound"}'::jsonb,
                   true, false)
                """,
                (
                    team_id, PIPELINE, MEMBERS[0],
                    team_id, PIPELINE, MEMBERS[0],
                    team_id, PIPELINE, MEMBERS[0],
                    team_id, PIPELINE, MEMBERS[1],
                ),
            )

            _seed_bitemporal_deal_versions(wconn, team_id)

            w_reader = Reader(wconn, team_id, actor=owner_actor)
            configure_forecast_program(
                w_reader,
                program="default",
                title="FY27 Sales Forecast",
                cadence="weekly",
                final_due_weekday=2,
                final_due_time_local="17:00",
                timezone="America/Chicago",
                nodes=[
                    {
                        "node_key": "cro",
                        "parent_key": None,
                        "layer_depth": 0,
                        "layer_label": "Executive",
                        "node_type": "rollup",
                        "display_name": "CRO Rollup",
                        "owner_email": "owner@fairharbor.example",
                    },
                    {
                        "node_key": "maya",
                        "parent_key": "cro",
                        "layer_depth": 1,
                        "layer_label": "AE",
                        "node_type": "rep",
                        "display_name": "Maya Chen",
                        "owner_email": MEMBERS[0],
                    },
                    {
                        "node_key": "sam",
                        "parent_key": "cro",
                        "layer_depth": 1,
                        "layer_label": "AE",
                        "node_type": "rep",
                        "display_name": "Sam Ortiz",
                        "owner_email": MEMBERS[1],
                    },
                ],
                now=AS_OF_DT,
            )
            submit_forecast(
                w_reader,
                program="default",
                node_key="maya",
                fiscal_period="FY27 Q4",
                commit_amount=220_000,
                most_likely_amount=310_000,
                best_case_amount=390_000,
                rationale="Partner boost and multi-year ARR normalized.",
                now=AS_OF_DT,
            )
            submit_forecast(
                w_reader,
                program="default",
                node_key="sam",
                fiscal_period="FY27 Q4",
                commit_amount=160_000,
                most_likely_amount=210_000,
                best_case_amount=260_000,
                rationale="Proposal commit gated to most likely.",
                now=AS_OF_DT,
            )

            # 2. Save versioned Workspace Rulebook with a `shared_rules` amount rule (`0010` + M3)
            rb_v1 = save_workspace_profile(
                w_reader,
                fiscal_year_start_month=2,
                revenue_field="amount",
                currency_code="USD",
                default_pipeline_id=PIPELINE,
                shared_rules=[],
                note="Initial FY27 Rulebook",
                confirm=True,
            )
            rb_v2 = save_workspace_profile(
                w_reader,
                shared_rules=[
                    {
                        "id": "annualize_multiyear",
                        "label": "Annualize multi-year deals",
                        "step": "amount",
                        "enabled": True,
                        "when": {"field": "dealtype", "op": "eq", "value": "multi_year"},
                        "adjust": {"multiply": 0.5},
                        "reason": "Normalize 2-year TCV to single-year ARR across packages",
                        "owner": "owner@fairharbor.example",
                    }
                ],
                note="Add Workspace Rulebook multi-year ARR rule",
                confirm=True,
            )
            expected_rb_version = int(rb_v2["rulebook_version"])
            assert expected_rb_version > int(rb_v1["rulebook_version"])
            assert [v["version"] for v in list_rulebook_versions(w_reader)][:2] == [
                expected_rb_version,
                int(rb_v1["rulebook_version"]),
            ]
            assert len(get_rulebook_version(w_reader, version=expected_rb_version)["shared_rules"]) == 1

            # 3. Fork `sales_forecast@v1` with sparse overrides, `rules.yaml` rules, and `v_deals_as_of` SQL slot
            fork_res = fork_package(
                w_reader,
                source_package="sales_forecast",
                new_name="revops_forecast",
                title="RevOps Custom Forecast",
                note="ForkOps 17 E2E integrated fork",
            )
            assert fork_res["ok"] is True

            pit_win_prob_sql = (
                "SELECT hubspot_id, "
                "CASE WHEN dealstage = 'Negotiation' THEN 0.72::numeric ELSE 0.38::numeric END AS win_probability, "
                "'As-of stage baseline'::text AS reason "
                "FROM forkops_query.v_deals_as_of WHERE is_open"
            )
            pkg_rules = [
                {
                    "id": "whale_cap",
                    "label": "Cap whale deals at $150K",
                    "step": "amount",
                    "enabled": True,
                    "when": {"field": "amount", "op": "gte", "value": 180000},
                    "adjust": {"cap": 150000},
                    "reason": "Prevent single mega-deal from distorting landing median",
                    "owner": "owner@fairharbor.example",
                },
                {
                    "id": "commit_gate",
                    "label": "Downgrade Proposal commits",
                    "step": "forecast_category",
                    "enabled": True,
                    "when": {
                        "all": [
                            {"field": "forecast_category", "op": "eq", "value": "commit"},
                            {"field": "dealstage", "op": "eq", "value": "Proposal"},
                        ]
                    },
                    "adjust": {"downgrade_to": "most_likely"},
                    "reason": "Deals still in Proposal cannot sit in Commit",
                    "owner": "owner@fairharbor.example",
                },
                {
                    "id": "partner_boost",
                    "label": "Partner sourced +8pp boost",
                    "step": "win_probability",
                    "enabled": True,
                    "when": {"field": "original_source", "op": "eq", "value": "partner"},
                    "adjust": {"add": 0.08},
                    "reason": "Partner-co-sold deals close 8pp higher historically",
                    "owner": "owner@fairharbor.example",
                },
            ]
            patch_res = patch_package(
                w_reader,
                package="revops_forecast",
                ops=[
                    {"op": "set_config", "config": {"slip_discount_pct": 12}},
                    {"op": "upsert_query", "name": "pit_win_prob", "sql": pit_win_prob_sql},
                    {"op": "set_slots", "slots": {"win_probability": "pit_win_prob"}},
                    {"op": "set_rules", "rules": pkg_rules},
                ],
                publish=True,
                note="Add rules.yaml (whale_cap, commit_gate, partner_boost) + v_deals_as_of win_probability slot",
            )
            assert patch_res["ok"] is True

            # Verify sparse `overrides` JSONB persisted on `workspace_package_versions` & lossless `rules.yaml` round-trip
            pstore = PackageStore(wconn, team_id)
            ver_row = pstore.get_version("revops_forecast")
            assert ver_row is not None
            persisted_overrides = ver_row.get("overrides")
            assert isinstance(persisted_overrides, dict)
            assert persisted_overrides.get("config_overrides", {}).get("slip_discount_pct") == 12
            assert {r["id"] for r in persisted_overrides.get("rules_added") or ()} == {
                "whale_cap",
                "commit_gate",
                "partner_boost",
            }
            assert persisted_overrides.get("slot_bindings", {}).get("win_probability") == "pit_win_prob"

            pkg_dir = tmp_path / "revops_forecast"
            spec_to_dir(
                ver_row["definition"],
                name="revops_forecast",
                version=ver_row["version"],
                out_dir=pkg_dir,
            )
            assert (pkg_dir / "rules.yaml").is_file()
            recompiled = dir_to_spec(pkg_dir, validate=True)
            assert [r["id"] for r in recompiled.spec.get("rules") or ()] == [
                "whale_cap",
                "commit_gate",
                "partner_boost",
            ]
            assert recompiled.spec.get("slots") == {"win_probability": "pit_win_prob"}

            # Grant Maya Viewer access strictly scoped to her own deals
            access_store = PackageAccessStore(wconn, team_id)
            access_store.grant_member(
                package_name="revops_forecast",
                email=MEMBERS[0],
                role="viewer",
                user_id=viewer_uid,
                row_scope={"owner_email": MEMBERS[0]},
                granted_by="owner@fairharbor.example",
            )

        # 4. Execute forked `sales_forecast` via `execute_package` as Owner (recording run lineage) & as Viewer
        with pool.transaction(read_only=True) as rconn, pool.transaction(read_only=False) as wconn:
            owner_reader = Reader(rconn, team_id, actor=owner_actor)
            owner_writer = Reader(wconn, team_id, actor=owner_actor)

            owner_exec = execute_package(
                owner_reader,
                package="revops_forecast",
                params={"period": "FY27 Q4", "as_of": AS_OF_STR},
                include_ui=False,
                writer=owner_writer,
            )

        sc = owner_exec["structured_content"]
        diag = sc["diagnostics"]
        assert sc["run_id"] is not None

        # 4a. Headless payload strictly under 120 KB
        owner_bytes = len(json.dumps(sc, default=str).encode("utf-8"))
        assert owner_bytes < HEADLESS_MAX_BYTES, f"Owner headless payload {owner_bytes} B >= {HEADLESS_MAX_BYTES} B"

        # 4b. Single application of Workspace Rulebook `shared_rules` + per-deal `calculation_trace`
        # Execute `include_ui=True` check is not required — `deal_inspection_docket` and `ml_deal_predictions`
        # carry per-deal traces; inspect `outputs` directly on `deal_inspection_docket` + direct `ml_deal_predictions`.
        docket_out = next(o for o in sc["outputs"] if o["id"] == "deal_inspection_docket")
        docket_by_id = {str(r["hubspot_id"]): r for r in docket_out["rows"]}

        # Also check full deal set via `execute_package(..., include_ui=True)` to verify all 4 seeded deals
        # even if docket cap trims beyond top-25 deals.
        with pool.transaction(read_only=True) as rconn:
            owner_reader = Reader(rconn, team_id, actor=owner_actor)
            sf_eng = get_base_engine("sales_forecast")
            assert sf_eng is not None
            # Verify docket rows present AND fetch full `ml_deal_predictions` from `execute_package` UI payload
            full_ui_exec = execute_package(
                owner_reader,
                package="revops_forecast",
                params={"period": "FY27 Q4", "as_of": AS_OF_STR},
                include_ui=True,
            )
            raw_packed = full_ui_exec["meta"]["package_v2_payload"]
            b64_data = raw_packed["data"] if isinstance(raw_packed, dict) else raw_packed
            ui_payload = json.loads(gzip.decompress(base64.b64decode(b64_data)).decode("utf-8"))
            ml_preds = {
                str(r["hubspot_id"]): r
                for r in ui_payload["datasets"]["ml_deal_predictions"]["rows"]
            }

        # Multi-year deal (`990101`): $100,000 * 0.5 MUST be $50,000 (single application, NOT $25,000!)
        multiyear = ml_preds["990101"]
        assert float(multiyear["amount"]) == 50_000.0
        my_amt_trace = [t for t in multiyear["calculation_trace"] if t["step"] == "amount"]
        assert len(my_amt_trace) == 2
        assert my_amt_trace[0]["source"] == "baseline" and float(my_amt_trace[0]["after"]) == 100_000.0
        assert my_amt_trace[1]["source"] == "rule"
        assert my_amt_trace[1]["rule_id"] == "annualize_multiyear"
        assert float(my_amt_trace[1]["before"]) == 100_000.0
        assert float(my_amt_trace[1]["after"]) == 50_000.0

        # Whale deal (`990102`): $220,000 capped to $150,000 by `whale_cap`
        whale = ml_preds["990102"]
        assert float(whale["amount"]) == 150_000.0
        whale_amt_trace = [t for t in whale["calculation_trace"] if t["step"] == "amount"]
        assert any(
            t["source"] == "rule" and t["rule_id"] == "whale_cap" and float(t["after"]) == 150_000.0
            for t in whale_amt_trace
        )

        # Partner deal (`990103`): v_deals_as_of SQL slot (0.72) + partner_boost (+0.08) -> 0.80 (80.0%)
        partner = ml_preds["990103"]
        assert abs(float(partner["win_probability_pct"]) - 80.0) < 1e-6
        partner_wp_trace = [t for t in partner["calculation_trace"] if t["step"] == "win_probability"]
        assert any(t["source"] == "sql_slot" and abs(float(t["after"]) - 0.72) < 1e-6 for t in partner_wp_trace)
        assert any(
            t["source"] == "rule"
            and t["rule_id"] == "partner_boost"
            and abs(float(t["before"]) - 0.72) < 1e-6
            and abs(float(t["after"]) - 0.80) < 1e-6
            for t in partner_wp_trace
        )

        # Commit gate deal (`990104`): Proposal commit downgraded to `most_likely`
        commit_gate_row = ml_preds["990104"]
        assert commit_gate_row.get("hubspot_category") == "most_likely"
        cg_cat_trace = [t for t in commit_gate_row["calculation_trace"] if t["step"] == "forecast_category"]
        assert any(
            t["source"] == "rule"
            and t["rule_id"] == "commit_gate"
            and t["before"] == "commit"
            and t["after"] == "most_likely"
            for t in cg_cat_trace
        )
        # Also verify `deal_inspection_docket` rows carry per-deal `calculation_trace`
        assert len(docket_by_id) > 0
        assert any(len(r.get("calculation_trace") or ()) > 0 for r in docket_by_id.values())

        # 4c. Valid point-in-time `v_deals_as_of` backtest
        bt = diag["backtest_status"]
        assert bt["status"] == "ok", f"Expected valid v_deals_as_of backtest, got {bt}"
        assert bt["basis"] == "v_deals_as_of"
        assert bt["quarters_evaluated"] >= 1
        assert bt["point_in_time_sql_slots"] == ["win_probability"]
        assert bt["live_sql_slots"] == []

        # 4d. Owner Diagnostics includes SQL slot preview; Viewer STRICTLY redacts raw SQL & query_ref!
        owner_slots_summary = diag["active_rules_summary"]["slots"]
        assert len(owner_slots_summary) == 1
        assert owner_slots_summary[0]["slot_name"] == "win_probability"
        assert owner_slots_summary[0]["query_ref"] == "pit_win_prob"
        assert "v_deals_as_of" in str(owner_slots_summary[0]["sql_preview"])

        with pool.transaction(read_only=True) as rconn:
            viewer_reader = Reader(rconn, team_id, actor=maya_viewer_actor)
            viewer_exec = execute_package(
                viewer_reader,
                package="revops_forecast",
                params={"period": "FY27 Q4", "as_of": AS_OF_STR},
                include_ui=False,
            )

        v_sc = viewer_exec["structured_content"]
        viewer_bytes = len(json.dumps(v_sc, default=str).encode("utf-8"))
        assert viewer_bytes < HEADLESS_MAX_BYTES
        v_slots_summary = v_sc["diagnostics"]["active_rules_summary"]["slots"]
        assert len(v_slots_summary) == 1
        assert "query_ref" not in v_slots_summary[0]
        assert "sql_preview" not in v_slots_summary[0]
        viewer_serialized = json.dumps(v_sc, default=str)
        assert "SELECT hubspot_id" not in viewer_serialized
        assert "pit_win_prob" not in viewer_serialized

        # 4e. Persisted `public.package_runs` lineage columns populated (`0010` + M3)
        with pool.transaction(read_only=True) as rconn:
            owner_reader = Reader(rconn, team_id, actor=owner_actor)
            recorded = get_recorded_run(owner_reader, sc["run_id"])
            assert "team_id" not in recorded
            assert recorded["rulebook_version"] == expected_rb_version
            assert recorded["parent_package_version"] == "sales_forecast@v1"
            assert isinstance(recorded["applied_rules_digest"], str)
            assert len(recorded["applied_rules_digest"]) == 64
            assert isinstance(recorded["rule_impacts"], dict)
            impact_ids = {it["id"] for it in recorded["rule_impacts"].get("items") or ()}
            assert {"annualize_multiyear", "whale_cap", "commit_gate", "partner_boost"}.issubset(impact_ids)

            # 5. `sales_analytics@v1` ForkOps 07 §9 golden parity on clean §9 workspace
            golden_reader = Reader(
                rconn,
                golden_team_id,
                actor=ActorContext(
                    team_id=golden_team_id,
                    actor_role="owner",
                    actor_email="owner@fairharbor.example",
                    actor_user_id=owner_uid,
                ),
            )
            sa_exec = execute_package(
                golden_reader,
                package="sales_analytics",
                params={"period": "FY27 Q4", "as_of": AS_OF_STR},
                include_ui=False,
            )
            sa_sc = sa_exec["structured_content"]
            assert len(json.dumps(sa_sc, default=str).encode("utf-8")) < HEADLESS_MAX_BYTES
            qp_out = next(o for o in sa_sc["outputs"] if o["id"] == "quota_pacing")
            assert qp_out["data"]["team"]["quota_total"] == 1_250_000.0
            sa_eng = get_base_engine("sales_analytics")
            assert sa_eng is not None
            sa_direct = sa_eng.compute_fn(
                golden_reader,
                as_of=AS_OF_STR,
                params={"period": "FY27 Q4"},
            )
            assert sa_direct["sections"]["quota_pacing"]["team"]["quota_total"] == Decimal(1_250_000)
    finally:
        try:
            with pool.transaction(read_only=False) as cconn:
                cconn.execute(
                    "UPDATE public.forecast_programs SET is_active = false WHERE team_id IN (%s, %s)",
                    (team_id, golden_team_id),
                )
        finally:
            pool.close()
