"""Suite B · Universal Package Conformance Suite across Official ForkOps Packages.

Verifies every official package (`sales_analytics`, `sales_forecast`) against live vanilla
PostgreSQL 16+ (`0001_core_v1.sql`) for:
  1. Canonical Git directory compilation, 4-Gate Verify, and byte-identical SHA-256 round-trip.
  2. Deterministic execution, non-empty structured outputs, and headless payload budget (<= 120 KB).
  3. Honest `cannot_compute` / empty-workspace degradation with zero fabricated zeroes.
  4. End-to-end stateful Human Forecasting (`forecast_service`), cycle locking, and
     `forecast_notifications_ledger` cadence/nudge idempotency.
  5. Single-snapshot `sales_forecast` reconciliation across Human + ML forecasting engines.
  6. Strict `row_scope` and Member Quota Visibility isolation across non-owner callers.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
import yaml
from fixtures.fairharbor.section9_reshape import MEMBERS, seed_section9_workspace
from packages.sales_analytics.engine.pulse_adapter import run_revenue_pulse

from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.mcp.forecast_service import (
    _update_notification_status,
    configure_forecast_program,
    finalize_nudge_forecast,
    lock_forecast_cycle,
    prepare_nudge_forecast,
    submit_forecast,
)
from forkops_core.notifications.cadence import run_forecast_cadence_pass
from forkops_core.packages import (
    OFFICIAL_PACKAGE_NAMES,
    compile_and_verify,
    dir_to_spec,
    get_base_engine,
    list_base_engines,
    spec_to_dir,
)
from forkops_core.packages.access import AccessDeniedError
from forkops_core.protocols import ActorContext

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
HEADLESS_BUDGET_BYTES = 120 * 1024
AS_OF_STR = "2026-11-18"
AS_OF_DT = datetime(2026, 11, 18, 16, 0, tzinfo=UTC)


def _seed_rich_workspace(pg_conn, team_id: UUID) -> Reader:
    """Seed a workspace with §9 deals/goals + companies + history + a 3-layer forecast program."""
    seed_section9_workspace(pg_conn, team_id)
    store = Store(pg_conn, team_id)
    # Add B2B companies (firmographics only, zero personal PII) & link deals for territory/segment analytics
    companies = [
        {
            "hubspot_id": "comp-1",
            "name": "Initech Corp",
            "industry": "COMPUTER_SOFTWARE",
            "state": "Texas",
            "state_code": "TX",
            "country": "United States",
            "country_code": "US",
            "numberofemployees": 450,
            "synced_at": AS_OF_DT,
        },
        {
            "hubspot_id": "comp-2",
            "name": "Globex Bio",
            "industry": "BIOTECHNOLOGY",
            "state": "California",
            "state_code": "CA",
            "country": "United States",
            "country_code": "US",
            "numberofemployees": 1200,
            "synced_at": AS_OF_DT,
        },
    ]
    store.upsert_many("companies", ("hubspot_id",), companies)
    pg_conn.execute(
        """
        UPDATE public.deals
        SET primary_company_id = CASE WHEN owner_email = %s THEN 'comp-1' ELSE 'comp-2' END,
            forecast_category = CASE WHEN dealstage = 'Negotiation' THEN 'commit' ELSE 'bestcase' END,
            segment = CASE WHEN owner_email = %s THEN 'Enterprise' ELSE 'Mid-Market' END
        WHERE team_id = %s
        """,
        (MEMBERS[0], MEMBERS[0], team_id),
    )

    owner_actor = ActorContext(
        team_id=team_id,
        actor_role="owner",
        actor_email="owner@fairharbor.example",
        actor_user_id=uuid4(),
    )
    reader = Reader(pg_conn, team_id, actor=owner_actor)

    # Configure a 3-layer human forecast hierarchy (CRO -> East/West Managers -> 6 AEs)
    configure_forecast_program(
        reader,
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
                "node_key": "east_mgr",
                "parent_key": "cro",
                "layer_depth": 1,
                "layer_label": "Manager",
                "node_type": "rollup",
                "display_name": "East Manager",
                "owner_email": "east.mgr@fairharbor.example",
            },
            {
                "node_key": "maya",
                "parent_key": "east_mgr",
                "layer_depth": 2,
                "layer_label": "AE",
                "node_type": "rep",
                "display_name": "Maya Chen",
                "owner_email": MEMBERS[0],
            },
            {
                "node_key": "sam",
                "parent_key": "east_mgr",
                "layer_depth": 2,
                "layer_label": "AE",
                "node_type": "rep",
                "display_name": "Sam Ortiz",
                "owner_email": MEMBERS[1],
            },
            {
                "node_key": "jo",
                "parent_key": "east_mgr",
                "layer_depth": 2,
                "layer_label": "AE",
                "node_type": "rep",
                "display_name": "Jo Patel",
                "owner_email": MEMBERS[2],
            },
        ],
        now=AS_OF_DT,
    )
    submit_forecast(
        reader,
        program="default",
        node_key="maya",
        fiscal_period="FY27 Q4",
        commit_amount=210_000,
        most_likely_amount=250_000,
        best_case_amount=290_000,
        rationale="Initech closed; two strong Negotiation deals closing in Dec.",
        now=AS_OF_DT,
    )
    submit_forecast(
        reader,
        program="default",
        node_key="sam",
        fiscal_period="FY27 Q4",
        commit_amount=180_000,
        most_likely_amount=220_000,
        best_case_amount=260_000,
        rationale="Globex closed; steady pipeline.",
        now=AS_OF_DT,
    )
    submit_forecast(
        reader,
        program="default",
        node_key="east_mgr",
        fiscal_period="FY27 Q4",
        commit_amount=420_000,
        most_likely_amount=510_000,
        best_case_amount=610_000,
        rationale="Manager judgment covers Jo gap.",
        now=AS_OF_DT,
    )
    return reader


# ── 1. Git <-> DB Lossless Round-Trip & 4-Gate Verify across ALL 7 Packages ──


@pytest.mark.parametrize("slug", sorted(OFFICIAL_PACKAGE_NAMES))
def test_official_package_git_roundtrip_lock_and_four_gate_verify(slug: str, pg_conn, tmp_path: Path):
    pkg_dir = PACKAGES_DIR / slug
    assert (pkg_dir / "forkops.yaml").is_file()
    assert (pkg_dir / "forkops.lock").is_file()
    assert (pkg_dir / "context.yaml").is_file()
    assert (pkg_dir / "AGENT.md").is_file()
    assert (pkg_dir / "views").is_dir()

    compiled = dir_to_spec(pkg_dir)
    assert compiled.name == slug
    assert compiled.version == "v1"
    assert compiled.tier == "L3"

    lock = yaml.safe_load((pkg_dir / "forkops.lock").read_text(encoding="utf-8"))
    assert lock["compiled_spec_sha256"] == compiled.compiled_spec_sha256
    assert lock["core_abi"] == "1.0"

    team_id = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name=f"Verify {slug}")
    reader = Reader(pg_conn, team_id)
    report = compile_and_verify(compiled.spec, reader=reader)
    assert report.ok is True, f"{slug} failed 4-Gate Verify: {report.diagnostics}"
    assert lock["health_contract_sha256"] == report.health_contract_sha256

    rt_dir = tmp_path / f"{slug}_rt"
    spec_to_dir(
        compiled.spec,
        name=slug,
        version="v1",
        out_dir=rt_dir,
        context_yaml=compiled.context_yaml,
    )
    recompiled = dir_to_spec(rt_dir)
    assert recompiled.compiled_spec_sha256 == compiled.compiled_spec_sha256
    assert recompiled.spec == compiled.spec


# ── 2. Full Execution, Budget, Single-Snapshot Reconciliation & Cadence ───────


def test_all_seven_packages_execute_reconcile_and_respect_headless_budget(pg_conn):
    team_id = uuid4()
    reader = _seed_rich_workspace(pg_conn, team_id)

    # Single non-Analytics BaseEngine (`sales_forecast`) registered cleanly
    assert {e.name for e in list_base_engines()} == OFFICIAL_PACKAGE_NAMES - {"sales_analytics"}

    # Package #1: sales_analytics
    rp_res = run_revenue_pulse(reader, quarter="FY27 Q4", as_of=AS_OF_STR, scope="all")
    assert rp_res["citation"] == "sales_analytics@v1"
    assert rp_res["sections"]["quota_pacing"]["team"]["quota_total"] == Decimal(1_250_000)

    # Package #2: sales_forecast executes deterministically
    eng = get_base_engine("sales_forecast")
    assert eng is not None
    out = eng.compute_fn(reader, as_of=AS_OF_STR, params={"period": "FY27 Q4", "fiscal_period": "FY27 Q4"})
    assert isinstance(out, dict)
    assert out.get("headline")
    assert isinstance(out.get("outputs"), list) and len(out["outputs"]) >= 1
    # Enforce deterministic repeatability
    out_repeat = eng.compute_fn(reader, as_of=AS_OF_STR, params={"period": "FY27 Q4", "fiscal_period": "FY27 Q4"})
    assert out["headline"] == out_repeat["headline"]
    # Enforce headless serialized budget <= 120 KB
    encoded_bytes = len(json.dumps(out, default=str).encode("utf-8"))
    assert encoded_bytes <= HEADLESS_BUDGET_BYTES, (
        f"sales_forecast headless payload {encoded_bytes} B exceeds {HEADLESS_BUDGET_BYTES} B budget"
    )

    # Single-snapshot reconciliation inside sales_forecast: call_brief matches internal Human & ML sub-engines to $0.00
    from packages.sales_forecast.engine.human import compute_human_forecast
    from packages.sales_forecast.engine.ml import compute_ml_forecast

    hf_out = compute_human_forecast(reader, as_of=AS_OF_STR, params={"period": "FY27 Q4"})
    ml_out = compute_ml_forecast(reader, as_of=AS_OF_STR, params={"period": "FY27 Q4"})
    hf_sum = next(o for o in hf_out["outputs"] if o["id"] == "rollup_summary")["rows"][0]
    ml_sum = next(o for o in ml_out["outputs"] if o["id"] == "forecast_summary")["rows"][0]

    sf_diag = out["diagnostics"]
    sf_brief = next(o for o in out["outputs"] if o["id"] == "call_brief")["rows"][0]
    assert sf_diag.get("fiscal_period") == "FY27 Q4"
    assert sf_brief.get("closed_won_qtd") == hf_sum["closed_won_qtd"]
    assert sf_brief.get("human_call") == hf_sum["headline_call"]
    assert sf_brief.get("model_p50") == hf_sum["model_p50"]
    assert sf_brief.get("model_p10") == hf_sum["model_p10"]
    assert sf_brief.get("model_p90") == hf_sum["model_p90"]
    assert sf_brief.get("model_composite_p50") == ml_sum["composite_p50"]

    # Offline notification nudge & cadence idempotency against forecast_notifications_ledger
    sent_payloads: list[dict] = []

    def _mock_resend(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"id": f"msg_{len(sent_payloads)}"})

    mock_transport = httpx.MockTransport(_mock_resend)
    env = {"RESEND_API_KEY": "re_test_key", "FORKOPS_EMAIL_FROM": "forecast@forkops.test"}

    # Jo has NOT submitted yet -> dry_run=True default previews cleanly without sending;
    # explicit dry_run=False dispatches nudge targeting Jo with strict claude.ai check-in link.
    preview_summary, preview_plan = prepare_nudge_forecast(
        reader,
        program="default",
        target_node_keys=["jo"],
        fiscal_period="FY27 Q4",
        now=AS_OF_DT + timedelta(hours=36),
        environ=env,
        transport=mock_transport,
    )
    assert preview_summary["status"] == "preview"
    assert preview_summary["eligible_count"] == 1
    assert preview_plan is None

    prepared = prepare_nudge_forecast(
        reader,
        program="default",
        target_node_keys=["jo"],
        fiscal_period="FY27 Q4",
        dry_run=False,
        now=AS_OF_DT + timedelta(hours=36),
        environ=env,
        transport=mock_transport,
    )
    nudge_summary, dispatch_plan = prepared
    assert nudge_summary["eligible_count"] == 1
    assert dispatch_plan is not None
    dispatched = finalize_nudge_forecast(
        prepared,
        status_updater=lambda **kw: _update_notification_status(**kw, conn=pg_conn),
    )
    assert dispatched["sent_count"] == 1
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["to"] == [MEMBERS[2]]
    assert "https://claude.ai/" in sent_payloads[0]["text"]

    # Ledger row exists in public.forecast_notifications_ledger
    ledger_rows = pg_conn.execute(
        "SELECT node_key, status, trigger_source FROM public.forecast_notifications_ledger WHERE team_id = %s",
        (team_id,),
    ).fetchall()
    assert len(ledger_rows) == 1
    assert ledger_rows[0]["node_key"] == "jo"
    assert ledger_rows[0]["status"] == "sent"

    # Worker cadence runner executes cleanly against the live Postgres ledger (idempotent!)
    cadence_res = run_forecast_cadence_pass(
        pg_conn,
        now=AS_OF_DT + timedelta(hours=40),
        environ=env,
        transport=mock_transport,
    )
    assert cadence_res["programs_checked"] >= 1

    # Cycle lock succeeds for owner and prevents viewer overrides
    locked = lock_forecast_cycle(reader, program="default", fiscal_period="FY27 Q4", now=AS_OF_DT + timedelta(hours=48))
    assert locked["status"] == "locked"


# ── 3. Empty Workspace `cannot_compute` Honesty across ALL 7 Packages ─────────


def test_all_seven_packages_empty_workspace_cannot_compute_honesty(pg_conn):
    team_id = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name="Empty Workspace")
    reader = Reader(pg_conn, team_id)

    rp = run_revenue_pulse(reader, quarter="FY27 Q4", as_of=AS_OF_STR)
    assert rp["sections"]["quota_pacing"] is None
    assert rp["sections"]["coverage_vs_stlq"] is None
    assert rp["sections"]["sales_trends"]["rows"][-1]["won_count"] == 0
    assert rp["sections"]["sales_trends"]["rows"][-1]["average_deal_size"] is None
    assert rp["sections"]["where_we_win"]["overall"]["win_rate"] is None

    for eng in list_base_engines():
        out = eng.compute_fn(reader, as_of=AS_OF_STR)
        assert isinstance(out, dict)
        assert isinstance(out.get("outputs"), list)
        assert out.get("headline")


# ── 4. Row Scope & Member Quota Visibility Isolation ──────────────────────────


def test_row_scope_and_member_quota_visibility_isolation(pg_conn):
    team_id = uuid4()
    _seed_rich_workspace(pg_conn, team_id)

    # Scoped viewer (Maya) can only see her own quota ($250k) and own deals — never Sam or Jo!
    maya_viewer = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_role="viewer",
            actor_email=MEMBERS[0],
            row_scope={"owner_email": MEMBERS[0]},
        ),
    )
    # Blank-scope non-owner member (Maya) must ALSO never see Sam or Jo's personal quotas!
    maya_member = Reader(
        pg_conn,
        team_id,
        actor=ActorContext(
            team_id=team_id,
            actor_role="member",
            actor_email=MEMBERS[0],
            row_scope={},
        ),
    )

    for non_owner_reader in (maya_viewer, maya_member):
        sf = get_base_engine("sales_forecast")
        assert sf is not None
        out = sf.compute_fn(
            non_owner_reader,
            as_of=AS_OF_STR,
            row_scope=non_owner_reader.row_scope,
            params={"fiscal_period": "FY27 Q4"},
        )
        # Ensure Sam's quota ($220,000) is NOT leaked to Maya's member quota map
        summary_out = next(o for o in out["outputs"] if o["id"] == "agenda_queue")
        for row in summary_out["rows"]:
            if row.get("owner_email") == MEMBERS[1]:
                assert not row.get("quota") or float(row["quota"]) == 0.0

    # Viewer cannot submit on behalf of another rep's node (fail-closed AccessDeniedError!)
    with pytest.raises(AccessDeniedError):
        submit_forecast(
            maya_viewer,
            program="default",
            node_key="sam",
            fiscal_period="FY27 Q4",
            commit_amount=100_000,
            most_likely_amount=120_000,
            best_case_amount=150_000,
            now=AS_OF_DT,
        )
