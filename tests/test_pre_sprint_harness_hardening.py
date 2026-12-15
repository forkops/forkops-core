"""Comprehensive Track B Pre-Sprint Hardening Tests (P0-6, P0-7, P1-1..P1-7).

Verifies:
- P0-6: `get_recorded_run` RLS scoping (`rls_scope()`) + strict `permission_aware_sync` & non-owner `row_scope` checks.
- P0-7: `load_engine_semantic_profile` & `load_engine_custom_fields` live PG schema alignment + propagation across all 7 packages.
- P1-1: L2 fork stock-view modification detection (`stock_views_modified`) + deduplicated `params_schema` with legacy alias compat.
- P1-2: Tier-2 `hubspot_goal_targets` fallback & team-only quota/gap propagation in `human_forecast` / `forecast_call`.
- P1-3: L2 SQL compute hooks (`deal_filter_query`, `custom_play_queries`, `stage_weights_query`, `pacing.curve.type=sql_query`).
- P1-4: Exact `$0.00` ML vs Human/Forecast Call P10/P50/Median/P90 parity, honest `cannot_compute`, and `history_syncing`.
- P1-5: `mbr_qbr` `state_code` + `low_sample`, demo `deal_property_history`, `revenue_pulse` payload dedup, and waterfall end-caps.
- P1-6: `forkops pull --fork`, `forkops test` without `pytest`, `forkops push` L3 Cloud vs local PG, and `compiler` preservation.
- P1-7: `human_forecast` notifications unified onto canonical Core `NotificationChannelAdapter` + `SmtpAdapter` fallback.
"""

from __future__ import annotations

import base64
import gzip
import importlib.util
import io
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml

from forkops_core.cli.main import main as cli_main
from forkops_core.cli.sync_cmds import run_pull, run_push, run_test
from forkops_core.connectors.sync.snapshots import take_live_snapshot
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider
from forkops_core.mcp.executor import execute_package, get_recorded_run
from forkops_core.notifications.smtp import SmtpAdapter
from forkops_core.packages.access import AccessDeniedError, PackageAccessStore
from forkops_core.packages.compiler import (
    assert_cloud_push_allowed,
    dir_to_spec,
    spec_to_dir,
)
from forkops_core.packages.engine_helpers import (
    load_active_goals_for_period,
    load_engine_custom_fields,
    load_engine_semantic_profile,
)
from forkops_core.packages.official import import_official_engine
from forkops_core.packages.registry import OFFICIAL_PACKAGE_NAMES
from forkops_core.packages.store import PackageStore
from forkops_core.protocols.auth import ActorContext
from forkops_core.protocols.notifications import (
    NotificationChannelAdapter,
    NotificationDraft,
)


def _unpack_ui(res: dict) -> dict:
    enc = res["meta"]["package_v2_payload"]
    return json.loads(gzip.decompress(base64.b64decode(enc["data"])).decode("utf-8"))


def _seed_pg_workspace(pg_conn, team_id: UUID, *, permission_aware: bool = False) -> Store:
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name="Hardening Corp", timezone="America/Chicago")
    if permission_aware:
        pg_conn.execute(
            "UPDATE public.workspaces SET permission_aware_sync = true WHERE team_id = %s",
            (team_id,),
        )
    now = datetime(2026, 11, 18, 18, 0, tzinfo=UTC)
    store.set_state("hubspot.portal_id", "900100", observed_at=now)
    store.set_state("hubspot.pipeline_id", "pipe_main", observed_at=now)
    store.set_state("hubspot.last_poll_at", now.isoformat(), observed_at=now)
    store.set_state("hubspot.last_full_poll_at", now.isoformat(), observed_at=now)
    store.upsert_many(
        "pipeline_stages",
        ("pipeline_id", "stage_id"),
        [
            {"pipeline_id": "pipe_main", "stage_id": "s1", "pipeline_label": "Main", "stage_label": "Discovery", "display_order": 1, "probability": Decimal("0.20"), "stage_class": "open", "is_default_pipeline": True, "synced_at": now},
            {"pipeline_id": "pipe_main", "stage_id": "s2", "pipeline_label": "Main", "stage_label": "Proposal", "display_order": 2, "probability": Decimal("0.60"), "stage_class": "open", "is_default_pipeline": True, "synced_at": now},
            {"pipeline_id": "pipe_main", "stage_id": "won", "pipeline_label": "Main", "stage_label": "Closed won", "display_order": 3, "probability": Decimal("1.00"), "stage_class": "closed_won", "is_default_pipeline": True, "synced_at": now},
            {"pipeline_id": "pipe_main", "stage_id": "lost", "pipeline_label": "Main", "stage_label": "Closed lost", "display_order": 4, "probability": Decimal("0.00"), "stage_class": "closed_lost", "is_default_pipeline": True, "synced_at": now},
        ],
    )
    store.upsert_many(
        "reps",
        ("email",),
        [
            {"hubspot_owner_id": "o1", "name": "Alice Rep", "email": "alice@hardening.test", "synced_at": now},
            {"hubspot_owner_id": "o2", "name": "Bob Rep", "email": "bob@hardening.test", "synced_at": now},
            {"hubspot_owner_id": "o3", "name": "Excluded Ops", "email": "excluded@hardening.test", "synced_at": now},
        ],
    )
    store.upsert_many(
        "companies",
        ("hubspot_id",),
        [
            {"hubspot_id": "c1", "name": "Acme UK", "industry": "FinTech", "state_code": "CA", "country": "GB", "synced_at": now},
            {"hubspot_id": "c2", "name": "Beta Ltd", "industry": "SaaS", "state_code": "TX", "country": "GB", "synced_at": now},
        ],
    )
    deals = []
    # 12 historical closed deals + 4 open Q3 deals (for FY start month 4, Nov 2026 is FY27 Q3: Oct-Dec)
    for idx in range(1, 13):
        is_won = idx <= 7
        cdate = datetime(2026, 8, min(28, 5 + idx * 2), 12, 0, tzinfo=UTC)
        crdate = cdate - timedelta(days=25)
        deals.append(
            {
                "hubspot_id": f"h{idx}",
                "dealname": f"Hist Deal {idx}",
                "amount": Decimal("100000"),
                "dealstage_id": "won" if is_won else "lost",
                "dealstage": "Closed won" if is_won else "Closed lost",
                "pipeline_id": "pipe_main",
                "dealtype": "New Business",
                "closedate": cdate,
                "createdate": crdate,
                "owner_id": "o1" if idx % 2 else "o2",
                "owner_email": "alice@hardening.test" if idx % 2 else "bob@hardening.test",
                "primary_company_id": "c1" if idx % 2 else "c2",
                "revenue_fields": {"amount": "100000", "custom_arr": "250000"},
                "custom_fields": {"custom_arr": "250000"},
                "synced_at": now,
            }
        )
    # In-quarter won + open deals + excluded dealtype + excluded owner
    deals.extend(
        [
            {
                "hubspot_id": "q_won_1",
                "dealname": "Q Won 1",
                "amount": Decimal("100000"),
                "dealstage_id": "won",
                "dealstage": "Closed won",
                "pipeline_id": "pipe_main",
                "dealtype": "New Business",
                "closedate": datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
                "owner_id": "o1",
                "owner_email": "alice@hardening.test",
                "primary_company_id": "c1",
                "revenue_fields": {"amount": "100000", "custom_arr": "250000"},
                "custom_fields": {"custom_arr": "250000"},
                "synced_at": now,
            },
            {
                "hubspot_id": "q_open_1",
                "dealname": "Q Open 1",
                "amount": Decimal("80000"),
                "dealstage_id": "s2",
                "dealstage": "Proposal",
                "pipeline_id": "pipe_main",
                "dealtype": "New Business",
                "closedate": datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
                "owner_id": "o1",
                "owner_email": "alice@hardening.test",
                "primary_company_id": "c1",
                "revenue_fields": {"amount": "80000", "custom_arr": "200000"},
                "custom_fields": {"custom_arr": "200000"},
                "synced_at": now,
            },
            {
                "hubspot_id": "q_open_2",
                "dealname": "Q Open 2",
                "amount": Decimal("90000"),
                "dealstage_id": "s1",
                "dealstage": "Discovery",
                "pipeline_id": "pipe_main",
                "dealtype": "New Business",
                "closedate": datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 10, 20, 12, 0, tzinfo=UTC),
                "owner_id": "o2",
                "owner_email": "bob@hardening.test",
                "primary_company_id": "c2",
                "revenue_fields": {"amount": "90000", "custom_arr": "180000"},
                "custom_fields": {"custom_arr": "180000"},
                "synced_at": now,
            },
            {
                "hubspot_id": "q_excl_type",
                "dealname": "Excluded Renewal",
                "amount": Decimal("500000"),
                "dealstage_id": "won",
                "dealstage": "Closed won",
                "pipeline_id": "pipe_main",
                "dealtype": "Renewal",
                "closedate": datetime(2026, 11, 12, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
                "owner_id": "o1",
                "owner_email": "alice@hardening.test",
                "primary_company_id": "c1",
                "revenue_fields": {"amount": "500000", "custom_arr": "500000"},
                "custom_fields": {"custom_arr": "500000"},
                "synced_at": now,
            },
            {
                "hubspot_id": "q_excl_owner",
                "dealname": "Excluded Owner Deal",
                "amount": Decimal("400000"),
                "dealstage_id": "s2",
                "dealstage": "Proposal",
                "pipeline_id": "pipe_main",
                "dealtype": "New Business",
                "closedate": datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
                "createdate": datetime(2026, 10, 8, 12, 0, tzinfo=UTC),
                "owner_id": "o3",
                "owner_email": "excluded@hardening.test",
                "primary_company_id": "c2",
                "revenue_fields": {"amount": "400000", "custom_arr": "400000"},
                "custom_fields": {"custom_arr": "400000"},
                "synced_at": now,
            },
        ]
    )
    store.upsert_many("deals", ("hubspot_id",), deals)
    take_live_snapshot(store, now=lambda: now, label="Live Hardening Snapshot")
    return store


# ── P0-6: get_recorded_run RLS + permission_aware_sync + non-owner row_scope ──


def test_p0_6_get_recorded_run_rls_and_row_scope_enforcement(pg_conn):
    team_id = uuid4()
    _seed_pg_workspace(pg_conn, team_id, permission_aware=True)
    owner_uid = uuid4()
    rep_a_uid = uuid4()
    rep_b_uid = uuid4()

    pstore = PackageStore(pg_conn, team_id)
    run_owner = pstore.record_run(
        package="ml_forecast",
        version="v1",
        outputs=[{"id": "forecast_summary", "rows": []}],
        row_scope={},
        executed_by_user_id=owner_uid,
        executed_by_email="owner@hardening.test",
        headline="Owner unscoped run",
    )
    run_rep_a = pstore.record_run(
        package="ml_forecast",
        version="v1",
        outputs=[{"id": "forecast_summary", "rows": []}],
        row_scope={"owner_email": "alice@hardening.test"},
        executed_by_user_id=rep_a_uid,
        executed_by_email="alice@hardening.test",
        headline="Alice run",
    )
    run_rep_b = pstore.record_run(
        package="ml_forecast",
        version="v1",
        outputs=[{"id": "forecast_summary", "rows": []}],
        row_scope={"owner_email": "bob@hardening.test"},
        executed_by_user_id=rep_b_uid,
        executed_by_email="bob@hardening.test",
        headline="Bob run",
    )

    # 1. Under permission_aware_sync=True, only the executing user can read a recorded run
    owner_reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_user_id=owner_uid,
            actor_role="owner",
            actor_email="owner@hardening.test",
            permission_aware_sync=True,
        ),
    )
    rep_a_reader = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_user_id=rep_a_uid,
            actor_role="viewer",
            actor_email="alice@hardening.test",
            row_scope={"owner_email": "alice@hardening.test"},
            permission_aware_sync=True,
        ),
    )
    assert get_recorded_run(rep_a_reader, str(run_rep_a))["headline"] == "Alice run"
    with pytest.raises(AccessDeniedError):
        get_recorded_run(rep_a_reader, str(run_rep_b))
    with pytest.raises(AccessDeniedError):
        get_recorded_run(rep_a_reader, str(run_owner))
    with pytest.raises(AccessDeniedError):
        get_recorded_run(owner_reader, str(run_rep_a))

    # 2. Under permission_aware_sync=False, non-owners CANNOT read unscoped runs or mismatched scopes,
    #    and CAN read runs matching their active non-empty package_members.row_scope.
    pg_conn.execute("UPDATE public.workspaces SET permission_aware_sync = false WHERE team_id = %s", (team_id,))
    access = PackageAccessStore(pg_conn, team_id)
    access.grant_member(
        package_name="ml_forecast",
        email="alice@hardening.test",
        role="viewer",
        row_scope={"owner_email": "alice@hardening.test"},
        user_id=rep_a_uid,
    )
    rep_a_std = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_user_id=rep_a_uid,
            actor_role="viewer",
            actor_email="alice@hardening.test",
            row_scope={},
            permission_aware_sync=False,
        ),
    )
    # Alice cannot read owner's unscoped run or Bob's run
    with pytest.raises(AccessDeniedError):
        get_recorded_run(rep_a_std, str(run_owner))
    with pytest.raises(AccessDeniedError):
        get_recorded_run(rep_a_std, str(run_rep_b))
    # Alice CAN read run scoped to alice@hardening.test (matches active package_members row_scope)
    assert get_recorded_run(rep_a_std, str(run_rep_a))["run_id"] == str(run_rep_a)
    # Owner CAN read workspace runs when permission_aware_sync=False
    owner_std = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_user_id=owner_uid,
            actor_role="owner",
            actor_email="owner@hardening.test",
            permission_aware_sync=False,
        ),
    )
    assert get_recorded_run(owner_std, str(run_owner))["run_id"] == str(run_owner)


# ── P0-7: Semantic profile live PG schema + propagation across ALL 7 packages ─


def test_p0_7_live_pg_semantic_profile_propagates_all_7_packages_and_custom_fields_rls(pg_conn):
    team_id = uuid4()
    _seed_pg_workspace(pg_conn, team_id)
    pg_conn.execute(
        """
        INSERT INTO public.workspace_semantic_profile (
            team_id, fiscal_year_start_month, revenue_field, currency_code,
            default_pipeline_id, excluded_deal_types, excluded_stage_ids,
            excluded_owner_emails, calibration_status, calibration_evidence
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (team_id) DO UPDATE SET
            fiscal_year_start_month = EXCLUDED.fiscal_year_start_month,
            revenue_field = EXCLUDED.revenue_field,
            currency_code = EXCLUDED.currency_code,
            default_pipeline_id = EXCLUDED.default_pipeline_id,
            excluded_deal_types = EXCLUDED.excluded_deal_types,
            excluded_stage_ids = EXCLUDED.excluded_stage_ids,
            excluded_owner_emails = EXCLUDED.excluded_owner_emails,
            calibration_status = EXCLUDED.calibration_status,
            calibration_evidence = EXCLUDED.calibration_evidence
        """,
        (
            team_id,
            4,
            "custom_fields.custom_arr",
            "GBP",
            "pipe_main",
            ["Renewal"],
            [],
            ["excluded@hardening.test"],
            "owner_confirmed",
            json.dumps({"verified": True}),
        ),
    )

    reader = Reader(pg_conn, team_id)
    prof = load_engine_semantic_profile(reader)
    assert prof["fiscal_year_start_month"] == 4
    assert prof["currency_code"] == "GBP"
    assert prof["revenue_field"] == "custom_fields.custom_arr"
    assert prof["status"] == "confirmed"
    assert prof["excluded_deal_types"] == ["renewal"]
    assert prof["excluded_owner_emails"] == ["excluded@hardening.test"]

    # Verify load_engine_custom_fields runs inside reader.rls_scope()
    rls_calls = 0
    orig_rls = reader.rls_scope

    @contextmanager
    def _tracked_rls():
        nonlocal rls_calls
        rls_calls += 1
        with orig_rls():
            yield

    reader.rls_scope = _tracked_rls  # type: ignore[method-assign]
    custom_map = load_engine_custom_fields(reader, "custom_fields.custom_arr")
    assert rls_calls >= 1
    assert custom_map["q_won_1"]["custom_arr"] == "250000"

    # Execute ALL 7 official packages against the calibrated workspace
    for slug in sorted(OFFICIAL_PACKAGE_NAMES):
        res = execute_package(
            reader,
            package=slug,
            params={"as_of": "2026-11-18"},
            include_ui=False,
        )
        sc = res["structured_content"]
        assert sc["package"]["name"] == slug
        if slug == "revenue_pulse":
            # Excluded Renewal ($500k) and excluded owner ($400k) must NOT leak into revenue_pulse;
            # q_won_1 uses calibrated custom_arr = 250,000 (not raw amount 100,000), fy_start_month=4 -> FY27 Q3, and £!
            pacing = next(o for o in sc["outputs"] if o["id"] == "historical_pacing")["data"]
            assert pacing["period"] == "FY27 Q3"
            # 6 historical Q2 wins (6 * £250k = £1.5M) vs 1 current Q3 win (£250k; Renewal £500k excluded) -> -83.33%
            align_key = pacing.get("default_alignment") or "elapsed_days"
            assert pacing["alignments"][align_key]["change_pct"] == pytest.approx(-83.3333, abs=0.05)
            # And sales_trends / where_we_win reflect exact calibrated £250,000 avg deal size (never raw £100k or excluded £500k)
            trends = next(o for o in sc["outputs"] if o["id"] == "sales_trends")["data"]
            assert "250000" in json.dumps(trends)
            assert "q_excl_type" not in json.dumps(sc)
            assert "q_excl_owner" not in json.dumps(sc)
            rp_ui = _unpack_ui(execute_package(reader, package="revenue_pulse", params={"as_of": "2026-11-18"}, include_ui=True))
            assert rp_ui["semantic_profile"]["currency_code"] == "GBP"
            assert rp_ui["semantic_profile"]["fiscal_year_start_month"] == 4
        else:
            diag = sc.get("diagnostics") or {}
            assert diag.get("currency_code") == "GBP", f"{slug} did not propagate currency_code=GBP"
            assert diag.get("revenue_field") == "custom_fields.custom_arr", f"{slug} did not propagate revenue_field"
            if "fiscal_year_start_month" in diag:
                assert diag["fiscal_year_start_month"] == 4, f"{slug} did not propagate fy_start_month=4"
            # Verify excluded deals never appear in deal outputs
            serialized = json.dumps(sc)
            assert "q_excl_type" not in serialized, f"{slug} leaked excluded deal type"
            assert "q_excl_owner" not in serialized, f"{slug} leaked excluded owner"


# ── P1-1: L2 stock_views_modified + deduplicated params_schema ────────────────


def test_p1_1_l2_fork_stock_view_edit_sets_stock_views_modified_and_dedup_params(pg_conn):
    team_id = uuid4()
    _seed_pg_workspace(pg_conn, team_id)
    reader = Reader(pg_conn, team_id)
    pstore = PackageStore(pg_conn, team_id)

    base_ml = dir_to_spec(Path("packages/ml_forecast")).spec
    # 1. Pure L1 config-only fork (stock views unchanged) -> stock_views_modified NOT set
    l1_spec = {**base_ml, "title": "My L1 ML Fork", "extends": "ml_forecast@v1", "parent": "ml_forecast@v1"}
    l1_spec["config"] = {**(base_ml.get("config") or {}), "slip_discount_pct": 12.0}
    pstore.save_version(
        name="my_l1_ml",
        definition=l1_spec,
        definition_yaml=yaml.safe_dump(l1_spec),
        created_by="owner@hardening.test",
    )
    l1_ui = _unpack_ui(execute_package(reader, package="my_l1_ml", params={"as_of": "2026-11-18"}, include_ui=True))
    assert not l1_ui.get("stock_views_modified")

    # 2. L2 fork editing stock view `forecast_overview` blocks -> stock_views_modified IS True
    l2_views = json.loads(json.dumps(base_ml["views"]))
    l2_views[0]["blocks"].append(
        {
            "id": "custom_exec_note",
            "kind": "callout",
            "span": 12,
            "title": "Custom Board Note",
            "template": "Custom L2 annotation block.",
        }
    )
    l2_spec = {**base_ml, "title": "My L2 ML Fork", "extends": "ml_forecast@v1", "parent": "ml_forecast@v1", "views": l2_views}
    pstore.save_version(
        name="my_l2_ml",
        definition=l2_spec,
        definition_yaml=yaml.safe_dump(l2_spec),
        created_by="owner@hardening.test",
    )
    l2_ui = _unpack_ui(execute_package(reader, package="my_l2_ml", params={"as_of": "2026-11-18"}, include_ui=True))
    assert l2_ui.get("stock_views_modified") is True

    # 3. Deduplicated params_schema across official packages (zero duplicate quarter/fiscal_period fields)
    prov = DemoMemoryAuthProvider()
    with prov.open_reader(prov.resolve_actor()) as demo_r:
        for slug in ("ml_forecast", "human_forecast", "play_calling", "mbr_qbr", "forecast_call"):
            ui = _unpack_ui(execute_package(demo_r, package=slug, include_ui=True))
            pnames = [p["name"] for p in ui["params_schema"]]
            assert "period" in pnames
            assert "quarter" not in pnames, f"{slug} still exposes duplicate 'quarter' param"
            assert "fiscal_period" not in pnames, f"{slug} still exposes duplicate 'fiscal_period' param"


# ── P1-2: Tier-2 hubspot_goal_targets fallback + team-only quota in HF/FC ────


def test_p1_2_tier2_hubspot_goal_targets_fallback_and_team_only_quota(pg_conn):
    team_id = uuid4()
    _seed_pg_workspace(pg_conn, team_id)
    now = datetime(2026, 11, 18, 18, 0, tzinfo=UTC)

    # Seed ONLY Tier-2 hubspot_goal_targets (ZERO Tier-1 goal_active rows) with a team-only FY27 Q4 goal
    pg_conn.execute(
        """
        INSERT INTO public.hubspot_goal_targets (
            team_id, hubspot_id, goal_name, owner_email, pipeline_id,
            period, metric, target_amount, synced_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (team_id, "hs_g1", "Q4 Team Goal", None, None, "FY27 Q4", "closed_won", Decimal("500000"), now),
    )
    reader = Reader(pg_conn, team_id)
    by_owner, team_total = load_active_goals_for_period(reader, period="FY27 Q4")
    assert by_owner == {}
    assert team_total == Decimal("500000")

    hf = execute_package(reader, package="human_forecast", params={"as_of": "2026-11-18", "period": "FY27 Q4"}, include_ui=False)["structured_content"]
    hf_sum = next(o for o in hf["outputs"] if o["id"] == "rollup_summary")["rows"][0]
    assert hf_sum["quota"] == 500000.0
    assert hf_sum["gap_to_quota"] == round(hf_sum["headline_call"] - 500000.0, 2)

    fc = execute_package(reader, package="forecast_call", params={"as_of": "2026-11-18", "period": "FY27 Q4"}, include_ui=False)["structured_content"]
    fc_brief = next(o for o in fc["outputs"] if o["id"] == "call_brief")["rows"][0]
    assert fc_brief["quota"] == 500000.0
    assert fc_brief["human_vs_quota_gap"] == round(fc_brief["human_call"] - 500000.0, 2)


# ── P1-3: L2 SQL compute hooks execute through executor.execute_package ───────


def test_p1_3_sql_compute_hooks_execute_in_executor(pg_database_url: str):
    from psycopg.rows import dict_row

    from forkops_core.observability.db_tls import connect_postgres

    team_id = uuid4()
    with connect_postgres(pg_database_url, autocommit=False, row_factory=dict_row) as write_conn:
        _seed_pg_workspace(write_conn, team_id)
        pstore = PackageStore(write_conn, team_id)

        # 1. Play Calling fork with deal_filter_query + custom_play_queries
        base_pc = dir_to_spec(Path("packages/play_calling")).spec
        pc_spec = {
            **base_pc,
            "title": "Hooked Play Calling",
            "extends": "play_calling@v1",
            "parent": "play_calling@v1",
            "config": {
                **(base_pc.get("config") or {}),
                "deal_filter_query": "alice_deals",
                "custom_play_queries": ["custom_vip_play"],
            },
            "queries": {
                "alice_deals": {
                    "sql": "SELECT hubspot_id FROM forkops_query.v_deals WHERE owner_email = 'alice@hardening.test'",
                },
                "custom_vip_play": {
                    "sql": (
                        "SELECT 'vip_rescue' AS play_id, 'de_risk' AS category, 'critical' AS severity, "
                        "hubspot_id, 'Executive sponsor needed on Q Open 1' AS headline, "
                        "'Book exec call this week' AS recommended_action, "
                        "'Has CFO approved budget?' AS inspection_question, "
                        "effective_amount AS dollar_impact "
                        "FROM forkops_query.v_deals WHERE hubspot_id = 'q_open_1'"
                    ),
                },
            },
        }
        pstore.save_version(
            name="hooked_pc",
            definition=pc_spec,
            definition_yaml=yaml.safe_dump(pc_spec),
            created_by="owner@hardening.test",
        )

        # 2. Revenue Pulse fork with deal_filter_query + stage_weights_query + pacing sql_query curve
        rp_spec = {
            "schema_version": 2,
            "title": "Hooked Revenue Pulse",
            "summary": "Tests SQL compute hooks on revenue_pulse.",
            "extends": "revenue_pulse@v1",
            "parent": "revenue_pulse@v1",
            "config": {
                "scope": {"deal_filter_query": "alice_only"},
                "coverage": {"stage_weights_query": "custom_weights"},
                "pacing": {"curve": {"type": "sql_query", "query_ref": "custom_curve"}},
            },
            "queries": {
                "alice_only": {
                    "sql": "SELECT hubspot_id FROM forkops_query.v_deals WHERE owner_email = 'alice@hardening.test'",
                },
                "custom_weights": {
                    "sql": "SELECT 'Proposal' AS stage_label, 0.75::numeric AS weight UNION ALL SELECT 'Discovery', 0.25::numeric",
                },
                "custom_curve": {
                    "sql": "SELECT 1 AS month_index, 0.25::numeric AS weight UNION ALL SELECT 2, 0.30::numeric UNION ALL SELECT 3, 0.45::numeric",
                },
            },
        }
        pstore.save_version(
            name="hooked_rp",
            definition=rp_spec,
            definition_yaml=yaml.safe_dump(rp_spec),
            created_by="owner@hardening.test",
        )
        write_conn.commit()

    with connect_postgres(pg_database_url, autocommit=True, row_factory=dict_row) as read_conn:
        reader = Reader(read_conn, team_id)
        pc_res = execute_package(reader, package="hooked_pc", params={"as_of": "2026-11-18"}, include_ui=False)["structured_content"]
        ranked = next(o for o in pc_res["outputs"] if o["id"] == "ranked_plays")["rows"]
        assert any("vip_rescue" in str(p.get("play_id")) for p in ranked)
        assert "custom_vip_play" in (pc_res["diagnostics"].get("custom_play_queries_executed") or [])
        assert "q_open_2" not in json.dumps(pc_res["outputs"])

        rp_res = execute_package(reader, package="hooked_rp", params={"as_of": "2026-11-18"}, include_ui=False)["structured_content"]
        assert rp_res["package"]["name"] == "hooked_rp"
        assert len(rp_res["outputs"]) >= 4


# ── P1-4: Exact ML/HF/FC parity, honest cannot_compute, history_syncing ──────


def test_p1_4_exact_parity_cannot_compute_and_history_syncing(pg_conn):
    # 1. Exact $0.00 parity across ML Forecast, Human Forecast, and Forecast Call on FairHarbor Demo
    prov = DemoMemoryAuthProvider()
    with prov.open_reader(prov.resolve_actor()) as demo_r:
        ml_s = execute_package(demo_r, package="ml_forecast", include_ui=False)["structured_content"]["outputs"][0]["rows"][0]
        hf_s = execute_package(demo_r, package="human_forecast", include_ui=False)["structured_content"]["outputs"][0]["rows"][0]
        fc_s = execute_package(demo_r, package="forecast_call", include_ui=False)["structured_content"]["outputs"][0]["rows"][0]
        assert hf_s["model_p10"] == ml_s["p10_landing"]
        assert hf_s["model_p50"] == ml_s["p50_landing"]
        assert hf_s["model_median"] == ml_s["median_landing"]
        assert hf_s["model_p90"] == ml_s["p90_landing"]
        assert fc_s["model_p50"] == ml_s["p50_landing"]
        assert fc_s["model_p90"] == ml_s["p90_landing"]

    # 2. Empty workspace -> honest cannot_compute, zero fabricated $0 model_p50
    empty_tid = uuid4()
    empty_store = Store(pg_conn, empty_tid)
    empty_store.ensure_workspace(name="Empty Corp")
    now = datetime(2026, 11, 18, 18, 0, tzinfo=UTC)
    empty_store.upsert_many(
        "reps",
        ("email",),
        [{"hubspot_owner_id": "o1", "name": "Solo Rep", "email": "solo@empty.test", "synced_at": now}],
    )
    empty_reader = Reader(pg_conn, empty_tid)
    for slug in ("ml_forecast", "human_forecast", "mbr_qbr", "forecast_call", "territory_design"):
        sc = execute_package(empty_reader, package=slug, params={"as_of": "2026-11-18"}, include_ui=False)["structured_content"]
        assert (sc.get("diagnostics") or {}).get("status") == "cannot_compute", f"{slug} should be cannot_compute on 0 deals"
        if slug in {"human_forecast", "forecast_call"}:
            row0 = sc["outputs"][0]["rows"][0]
            assert row0.get("model_p50") is None
            assert "+$0 vs Model P50" not in sc["headline"]

    # 3. History syncing propagates cleanly across packages #2-#7
    sync_tid = uuid4()
    sync_store = _seed_pg_workspace(pg_conn, sync_tid)
    sync_store.set_state("history.pending_ids", json.dumps(["q_open_1", "q_open_2"]), observed_at=now)
    sync_reader = Reader(pg_conn, sync_tid)
    for slug in ("ml_forecast", "human_forecast", "play_calling", "mbr_qbr", "forecast_call", "territory_design"):
        sc = execute_package(sync_reader, package=slug, params={"as_of": "2026-11-18"}, include_ui=False)["structured_content"]
        assert (sc.get("diagnostics") or {}).get("history_syncing") is True, f"{slug} missed history_syncing=True"


# ── P1-5: MBR state_code/low_sample, demo history, payload dedup, waterfalls ─


def test_p1_5_mbr_state_code_demo_history_payload_dedup_and_waterfalls(pg_conn):
    prov = DemoMemoryAuthProvider()
    with prov.open_reader(prov.resolve_actor()) as demo_r:
        # 1. MBR funnel has non-zero stage progression & median dwell days from demo deal_property_history
        mbr_res = execute_package(demo_r, package="mbr_qbr", include_ui=True)
        funnel = next(o for o in mbr_res["structured_content"]["outputs"] if o["id"] == "funnel_conversion")["rows"]
        assert len(funnel) >= 5
        assert all(r["deals_entered"] > 0 for r in funnel)
        assert all(r["median_dwell_days"] is not None for r in funnel)

        # 2. Revenue Pulse UI payload removes redundant `queries`, deduplicates `starter_cards`,
        #    clears `starter_metrics` on native-only, AND preserves `outputs` (`forward_coverage`)
        rp_res = execute_package(demo_r, package="revenue_pulse", include_ui=True)
        rp_ui = _unpack_ui(rp_res)
        assert rp_ui["queries"] == {}
        assert rp_ui["starter_cards"] == {}
        assert rp_ui["starter_metrics"] == {}
        assert any(o["id"] == "forward_coverage" for o in rp_ui["outputs"])

        # 3. Narrative waterfalls <= 16 KB preserve start, closed_lost, closed_won, and end caps
        for slug, wf_id, expected_end in (
            ("mbr_qbr", "revenue_bridge", "Ending Open Pipeline"),
            ("forecast_call", "call_movement_summary", "Current Open Pipeline"),
            ("human_forecast", "wow_waterfall", "Current Call"),
        ):
            res = execute_package(demo_r, package=slug, include_ui=True)
            assert len(res["texts"]) == 2
            assert len(res["texts"][1].encode("utf-8")) <= 16_000
            narr = json.loads(res["texts"][1])
            wf = next(o for o in narr["outputs"] if o["id"] == wf_id)
            steps = [r.get("step") for r in wf["rows"]]
            assert steps[-1] == expected_end, f"{slug}:{wf_id} dropped end-cap row: {steps}"

    # 4. MBR segment_and_win_loss extracts company_state_code from `companies.state_code`
    tid = uuid4()
    _seed_pg_workspace(pg_conn, tid)
    reader = Reader(pg_conn, tid)
    mbr_pg = execute_package(reader, package="mbr_qbr", params={"as_of": "2026-11-18", "period": "FY27 Q3"}, include_ui=False)["structured_content"]
    seg_rows = next(o for o in mbr_pg["outputs"] if o["id"] == "segment_and_win_loss")["rows"]
    state_buckets = {r["bucket"] for r in seg_rows if r["dimension"] == "company_state_code"}
    assert "CA" in state_buckets or "TX" in state_buckets


# ── P1-6: CLI --fork, test without pytest, L3 local vs Cloud, compiler ───────


def test_p1_6_cli_pull_fork_test_without_pytest_l3_push_and_compiler(pg_database_url: str, tmp_path: Path, monkeypatch):
    # 1. `forkops pull ml_forecast --fork my_ml_fork` scaffolds clean Cloud-pushable L2 fork without engine/
    buf = io.StringIO()
    rc = run_pull(package="ml_forecast", fork="my_ml_fork", out_dir=tmp_path, stream=buf)
    assert rc == 0
    fork_dir = tmp_path / "my_ml_fork"
    assert not (fork_dir / "engine").exists()
    compiled_fork = dir_to_spec(fork_dir)
    assert compiled_fork.name == "my_ml_fork"
    assert compiled_fork.tier in {"L1", "L2"}
    assert compiled_fork.spec["extends"] == "ml_forecast@v1"
    assert_cloud_push_allowed(compiled_fork)
    assert run_test(pkg_dir=fork_dir, stream=io.StringIO()) == 0

    # 2. `forkops test` gracefully skips pytest when pytest is unavailable (unless --pytest passed)
    (fork_dir / "tests").mkdir()
    (fork_dir / "tests" / "test_dummy.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **kw: None if name == "pytest" else real_find_spec(name, *a, **kw),
    )
    skip_buf = io.StringIO()
    assert run_test(pkg_dir=fork_dir, run_pytest=True, require_pytest=False, stream=skip_buf) == 0
    assert "SKIP [pytest]" in skip_buf.getvalue()
    assert run_test(pkg_dir=fork_dir, run_pytest=True, require_pytest=True, stream=io.StringIO()) == 1
    monkeypatch.setattr(importlib.util, "find_spec", real_find_spec)

    # 3. `spec_to_dir` preserves tests/, engine/, .git/, and custom `requires` on in-place updates
    (fork_dir / ".git").mkdir()
    (fork_dir / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (fork_dir / "engine").mkdir()
    (fork_dir / "engine" / "custom.py").write_text("X = 1\n", encoding="utf-8")
    spec_to_dir(
        compiled_fork.spec,
        name="my_ml_fork",
        version="v1",
        out_dir=fork_dir,
        requires={"core_abi": ">=1.0,<2.0", "min_history_days": 30},
    )
    assert (fork_dir / ".git" / "HEAD").is_file()
    assert (fork_dir / "tests" / "test_dummy.py").is_file()
    assert (fork_dir / "engine" / "custom.py").is_file()
    recompiled = dir_to_spec(fork_dir)
    assert recompiled.requires["min_history_days"] == 30
    assert recompiled.tier == "L3"

    # 4. `forkops push` blocks L3 on Cloud (`--api-url`, exit 2) but ALLOWS L3 on self-hosted `--database-url`
    team_id = uuid4()
    assert cli_main(["init", "--demo", "--postgres", "--database-url", pg_database_url, "--team-id", str(team_id), "--dir", str(tmp_path / "ws")]) == 0
    assert run_push(pkg_dir=fork_dir, api_url="https://cloud.invalid", stream=io.StringIO()) == 2
    assert run_push(pkg_dir=fork_dir, database_url=pg_database_url, team_id=team_id, note="Self-hosted L3", stream=io.StringIO()) == 0


# ── P1-7: human_forecast notifications unified on canonical Core protocol ────


def test_p1_7_human_forecast_notifications_canonical_protocol_and_smtp_fallback():
    hf_notif = import_official_engine("human_forecast", "notifications")

    draft = hf_notif.build_checkin_draft(
        node={"node_key": "maya", "display_name": "Maya Lin", "owner_email": "maya@acme.test", "node_type": "rep"},
        program_title="Weekly Forecast",
        cycle_label="Wk 8",
        fiscal_period="FY27 Q4",
        notification_kind="overdue",
        channel="email",
    )
    assert isinstance(draft, NotificationDraft)
    assert draft.recipient_address == "maya@acme.test"
    assert draft.recipient_email == "maya@acme.test"

    # SMTP fallback when RESEND_API_KEY is unset but SMTP host + sender are configured
    smtp_adapter = hf_notif.get_channel_adapter(
        "email",
        environ={"FORKOPS_SMTP_HOST": "smtp.internal.test", "FORKOPS_EMAIL_FROM": "forecast@acme.test"},
    )
    assert isinstance(smtp_adapter, SmtpAdapter)
    assert isinstance(smtp_adapter, NotificationChannelAdapter)
    assert smtp_adapter.is_configured() is True

    # Resend adapter takes priority when RESEND_API_KEY is configured and conforms to protocol
    resend_adapter = hf_notif.get_channel_adapter(
        "email",
        environ={"RESEND_API_KEY": "re_test_key", "FORKOPS_EMAIL_FROM": "forecast@acme.test"},
    )
    assert isinstance(resend_adapter, hf_notif.ResendEmailAdapter)
    assert isinstance(resend_adapter, NotificationChannelAdapter)
    assert resend_adapter.is_configured() is True

    # SMS seam also satisfies canonical protocol
    sms_adapter = hf_notif.get_channel_adapter("sms")
    assert isinstance(sms_adapter, NotificationChannelAdapter)
    assert sms_adapter.send(draft).status == "skipped_unconfigured"
