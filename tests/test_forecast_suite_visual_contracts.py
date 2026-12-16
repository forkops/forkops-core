"""Contract tests for Wave 1B Forecast Suite Visual Polish (human_forecast, ml_forecast, forecast_call)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from packages.human_forecast.engine import compute_human_forecast
from packages.ml_forecast.engine import compute_ml_forecast

from forkops_core.mcp.demo_memory import DEMO_FAIRHARBOR_TEAM_ID, DemoMemoryReader
from forkops_core.mcp.executor import execute_package
from forkops_core.packages import dir_to_spec
from forkops_core.protocols import ActorContext

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"
HEADLESS_BUDGET_BYTES = 120_000
NARRATIVE_BUDGET_BYTES = 16_000


class _StubReader:
    """Minimal offline reader stub for deterministic edge-case testing (<5 closed deals, >50 open deals)."""

    def __init__(
        self,
        *,
        deals: list[dict[str, Any]],
        reps: list[dict[str, Any]],
        portal_id: str = "777000111",
        actor_role: str = "owner",
    ) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {
            "deals": deals,
            "reps": reps,
            "sync_state": [
                {"key": "hubspot.portal_id", "value": portal_id},
                {"key": "hubspot.pipeline_id", "value": "default"},
                {"key": "workspace.timezone", "value": "America/Chicago"},
            ],
            "deal_property_history": [],
            "pipeline_stages": [],
            "goals": [],
            "goal_targets": [],
        }
        self.actor = ActorContext(
            team_id=DEMO_FAIRHARBOR_TEAM_ID,
            actor_role=actor_role,  # type: ignore[arg-type]
            is_demo=False,
        )
        self.actor_role = actor_role

    def rows(self, table: str) -> list[dict[str, Any]]:
        return list(self._tables.get(table, ()))

    def semantic_profile(self) -> dict[str, Any]:
        return {
            "fiscal_year_start_month": 2,
            "revenue_field": "amount",
            "currency_code": "USD",
            "default_pipeline_id": "default",
        }


def _demo_reader(*, role: str = "owner", row_scope: dict[str, str] | None = None) -> DemoMemoryReader:
    return DemoMemoryReader(
        actor=ActorContext(
            team_id=DEMO_FAIRHARBOR_TEAM_ID,
            actor_role=role,  # type: ignore[arg-type]
            row_scope=row_scope or {},
            is_demo=True,
        )
    )


def _outputs_map(structured: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {str(o["id"]): list(o.get("rows") or ()) for o in (structured.get("outputs") or ())}


# ── 1. human_forecast: open_pipeline, open_deals, parity, capping & scoping ──


def test_human_forecast_emits_open_pipeline_and_open_deals_matching_ml_forecast():
    reader = _demo_reader(role="owner")
    hf_sc = execute_package(reader, package="human_forecast", include_ui=False)["structured_content"]
    ml_sc = execute_package(reader, package="ml_forecast", include_ui=False)["structured_content"]

    hf_outs = _outputs_map(hf_sc)
    ml_outs = _outputs_map(ml_sc)

    hf_sum = hf_outs["rollup_summary"][0]
    ml_sum = ml_outs["forecast_summary"][0]
    assert hf_sum["open_pipeline"] > 0
    assert hf_sum["open_pipeline"] == pytest.approx(ml_sum["open_pipeline"], abs=0.01)
    assert hf_sum["open_deal_count"] == ml_sum["open_deal_count"]

    open_deals = hf_outs["open_deals"]
    assert len(open_deals) == len(ml_outs["deal_predictions"]) == 11
    # Sorted descending by amount
    amounts = [float(r["amount"]) for r in open_deals]
    assert amounts == sorted(amounts, reverse=True)

    required_keys = {
        "hubspot_id",
        "dealname",
        "amount",
        "stage",
        "dealstage",
        "close_date",
        "owner_email",
        "owner_name",
        "win_probability_pct",
        "expected_value",
        "risk_flag",
        "hubspot_url",
    }
    for row in open_deals:
        assert required_keys.issubset(row.keys())
        assert row["stage"] == row["dealstage"]
        assert str(row["hubspot_url"]).startswith("https://app.hubspot.com/contacts/999000001/record/0-3/")


def test_human_forecast_open_deals_respects_row_scope_isolation():
    maya_email = "maya@fairharbor.example"
    scoped_reader = _demo_reader(role="viewer", row_scope={"owner_email": maya_email})
    hf_sc = execute_package(scoped_reader, package="human_forecast", include_ui=False)["structured_content"]
    hf_outs = _outputs_map(hf_sc)

    open_deals = hf_outs["open_deals"]
    assert len(open_deals) > 0
    assert all(row["owner_email"] == maya_email for row in open_deals)
    assert hf_outs["rollup_summary"][0]["open_pipeline"] == pytest.approx(
        sum(float(r["amount"]) for r in open_deals),
        abs=0.01,
    )


def test_human_forecast_open_deals_caps_at_50_and_survives_ml_cannot_compute():
    reps = [{"name": "Alex Rep", "email": "alex@stub.test", "hubspot_owner_id": "1"}]
    # 60 open deals in FY27 Q4 and only 2 closed deals (< 5 -> ml_forecast returns cannot_compute)
    deals: list[dict[str, Any]] = [
        {
            "hubspot_id": str(1000 + i),
            "dealname": f"Closed Deal {i}",
            "amount": Decimal("10000"),
            "dealstage": "closedwon",
            "closedate": date(2026, 11, 5),
            "createdate": date(2026, 9, 1),
            "owner_email": "alex@stub.test",
            "pipeline_id": "default",
        }
        for i in range(2)
    ] + [
        {
            "hubspot_id": str(2000 + i),
            "dealname": f"Open Deal {i:02d}",
            "amount": Decimal(str(10_000 + i * 1_000)),
            "dealstage": "Proposal",
            "closedate": date(2026, 12, 15),
            "createdate": date(2026, 10, 10),
            "owner_email": "alex@stub.test",
            "pipeline_id": "default",
        }
        for i in range(60)
    ]
    reader = _StubReader(deals=deals, reps=reps)

    res = compute_human_forecast(reader, as_of="2026-11-18", params={"fiscal_period": "FY27 Q4"})
    outs = _outputs_map(res)
    assert res["diagnostics"]["ml_status"] == "cannot_compute"
    assert len(outs["open_deals"]) == 50
    expected_total_pipe = sum(10_000 + i * 1_000 for i in range(60))
    assert outs["rollup_summary"][0]["open_pipeline"] == pytest.approx(expected_total_pipe, abs=0.01)
    assert outs["rollup_summary"][0]["open_deal_count"] == 60
    # Top deal by amount comes first
    assert outs["open_deals"][0]["amount"] == 69_000.0
    assert outs["open_deals"][0]["hubspot_url"] == "https://app.hubspot.com/contacts/777000111/record/0-3/2059"


# ── 2. Viewer RBAC, Diagnostics & Workflow Restrictions ──────────────────────


@pytest.mark.parametrize("slug", ("human_forecast", "forecast_call"))
def test_org_viewer_never_receives_owner_setup_or_can_write(slug: str):
    owner_sc = execute_package(_demo_reader(role="owner"), package=slug, include_ui=False)["structured_content"]
    viewer_sc = execute_package(_demo_reader(role="viewer"), package=slug, include_ui=False)["structured_content"]

    owner_diag = owner_sc["diagnostics"]
    viewer_diag = viewer_sc["diagnostics"]

    assert owner_diag["actor_role"] == "owner"
    assert owner_diag["can_write"] is True
    assert "program_setup" in owner_diag
    assert "roster_drift" in owner_diag

    assert viewer_diag["actor_role"] == "viewer"
    assert viewer_diag["can_write"] is False
    assert "program_setup" not in viewer_diag
    assert "roster_drift" not in viewer_diag


def test_write_workflows_restricted_to_owner_role():
    hf_spec = dir_to_spec(PACKAGES_DIR / "human_forecast").spec
    hf_wfs = {w["id"]: w["allowed_roles"] for w in hf_spec["workflows"]}
    assert hf_wfs["chase_overdue_submissions"] == ["owner"]
    assert "viewer" in hf_wfs["manager_override_review"]

    fc_spec = dir_to_spec(PACKAGES_DIR / "forecast_call").spec
    fc_wfs = {w["id"]: w["allowed_roles"] for w in fc_spec["workflows"]}
    assert fc_wfs["forecast_call_run"] == ["owner"]
    assert fc_wfs["forecast_call_followup"] == ["owner"]
    assert "viewer" in fc_wfs["forecast_call_prepare"]


# ── 3. Payload Budgets (Owner & Viewer, Headless <= 120 KB, Narrative <= 16 KB)


@pytest.mark.parametrize("role", ("owner", "viewer"))
@pytest.mark.parametrize("slug", ("human_forecast", "ml_forecast", "forecast_call"))
def test_forecast_suite_payload_budgets_owner_and_viewer(role: str, slug: str):
    reader = _demo_reader(role=role)
    hl = execute_package(reader, package=slug, include_ui=False)
    ui = execute_package(reader, package=slug, include_ui=True)

    hl_bytes = len(json.dumps(hl["structured_content"], default=str).encode("utf-8"))
    narrative_bytes = len(ui["texts"][1].encode("utf-8"))

    assert hl_bytes <= HEADLESS_BUDGET_BYTES, f"{slug} ({role}) headless {hl_bytes} B > {HEADLESS_BUDGET_BYTES} B"
    assert narrative_bytes <= NARRATIVE_BUDGET_BYTES, f"{slug} ({role}) narrative {narrative_bytes} B > {NARRATIVE_BUDGET_BYTES} B"


# ── 4. ml_forecast cannot_compute Honesty & KPI Tone Hygiene ─────────────────


def test_ml_forecast_cannot_compute_with_fewer_than_five_closed_deals():
    reps = [{"name": "Solo AE", "email": "solo@stub.test", "hubspot_owner_id": "1"}]
    deals = [
        {
            "hubspot_id": str(10 + i),
            "dealname": f"Closed {i}",
            "amount": Decimal("25000"),
            "dealstage": "closedwon",
            "closedate": date(2026, 10, 15),
            "createdate": date(2026, 8, 1),
            "owner_email": "solo@stub.test",
            "pipeline_id": "default",
        }
        for i in range(4)
    ] + [
        {
            "hubspot_id": "99",
            "dealname": "Big Open Deal",
            "amount": Decimal("200000"),
            "dealstage": "Negotiation",
            "closedate": date(2026, 12, 20),
            "createdate": date(2026, 10, 1),
            "owner_email": "solo@stub.test",
            "pipeline_id": "default",
        }
    ]
    res = compute_ml_forecast(_StubReader(deals=deals, reps=reps), as_of="2026-11-18")
    assert res["status"] == "cannot_compute"
    assert res["diagnostics"]["model_tier"] == "cannot_compute"
    assert res["diagnostics"]["historical_closed_deals"] == 4
    assert res["diagnostics"]["minimum_required"] == 5
    row0 = res["outputs"][0]["rows"][0]
    assert row0["status"] == "cannot_compute"
    assert "p50_landing" not in row0


def test_ml_forecast_overview_kpis_omit_misleading_static_tones_and_emit_hubspot_urls():
    ml_spec = dir_to_spec(PACKAGES_DIR / "ml_forecast").spec
    overview = next(v for v in ml_spec["views"] if v["id"] == "forecast_overview")
    kpi_block = next(b for b in overview["blocks"] if b["id"] == "forecast_kpis")
    by_field = {item["field"]: item for item in kpi_block["items"]}
    assert "tone" not in by_field["p50_landing"]
    assert "tone" not in by_field["composite_p50"]

    ml_sc = execute_package(_demo_reader(role="owner"), package="ml_forecast", include_ui=False)["structured_content"]
    preds = _outputs_map(ml_sc)["deal_predictions"]
    assert len(preds) == 11
    for row in preds:
        assert row.get("owner_email")
        assert str(row.get("hubspot_url") or "").startswith("https://app.hubspot.com/contacts/999000001/record/0-3/")


# ── 5. forecast_call Ledger, Trailing Accuracy, Agenda & Docket Contracts ────


def test_forecast_call_subscreen_contracts_and_movement_identity():
    fc_sc = execute_package(_demo_reader(role="owner"), package="forecast_call", include_ui=False)["structured_content"]
    outs = _outputs_map(fc_sc)

    ledger = outs["call_decisions_ledger"]
    assert len(ledger) >= 14
    for row in ledger:
        assert {"entry_type", "node_key", "display_name", "owner_email", "category", "status", "detail", "recorded_at"}.issubset(
            row.keys()
        )

    trailing = outs["trailing_accuracy_panel"]
    sections = {r["panel_section"] for r in trailing}
    assert {"weekly_stability", "completed_quarter_accuracy", "overall_benchmark"}.issubset(sections)

    agenda = outs["agenda_queue"]
    assert len(agenda) == 9
    assert [r["priority_rank"] for r in agenda] == list(range(1, 10))
    for row in agenda:
        assert {"dollars_at_risk", "active_play_count", "top_inspection_focus"}.issubset(row.keys())

    docket = outs["deal_inspection_docket"]
    assert len(docket) == 11
    for row in docket:
        assert row.get("inspection_question")
        assert row.get("recommended_action")
        assert str(row.get("hubspot_url") or "").startswith("https://app.hubspot.com/contacts/999000001/record/0-3/")

    # Exact bridge identity on call_movement_summary
    mv = {r["step_id"]: Decimal(str(r["amount"])) for r in outs["call_movement_summary"]}
    lhs = (
        mv["start_open"]
        + mv["new"]
        + mv["expanded"]
        + mv["pulled_in"]
        + mv["slipped_out"]
        + mv["contracted"]
        + mv["closed_lost"]
        + mv["closed_won"]
    )
    assert lhs == mv["end_open"]


# ── 6. v1.1.3 Configurable Forecast Category Labels & Worst Case Alias ───────


@pytest.mark.parametrize("slug", ("human_forecast", "forecast_call"))
@pytest.mark.parametrize("role", ("owner", "viewer"))
def test_default_category_labels_are_worst_case_most_likely_best_case(slug: str, role: str):
    sc = execute_package(_demo_reader(role=role), package=slug, include_ui=False)["structured_content"]
    assert sc["diagnostics"]["category_labels"] == ["Worst Case", "Most Likely", "Best Case"]
    if role == "owner":
        assert sc["diagnostics"]["program_setup"]["category_labels"] == ["Worst Case", "Most Likely", "Best Case"]


def test_category_labels_validation_presets_and_primary_normalization():
    from packages.human_forecast.engine.rollup import (
        CATEGORY_LABEL_PRESETS,
        DEFAULT_CATEGORY_LABELS,
        normalize_primary_category,
        resolve_category_labels,
        validate_category_labels,
    )

    assert validate_category_labels(None) is None
    assert validate_category_labels("standard") == list(DEFAULT_CATEGORY_LABELS)
    assert validate_category_labels("board_commit") == list(CATEGORY_LABEL_PRESETS["board_commit"])
    assert validate_category_labels("clari") == ["Commit", "Most Likely", "Best Case"]
    assert validate_category_labels(["Floor", "Target", "Stretch"]) == ["Floor", "Target", "Stretch"]

    assert resolve_category_labels({"config": {"category_labels": ["Commit", "Most Likely", "Best Case"]}}) == [
        "Commit",
        "Most Likely",
        "Best Case",
    ]
    assert resolve_category_labels({"config": {}}) == ["Worst Case", "Most Likely", "Best Case"]
    assert resolve_category_labels(None) == ["Worst Case", "Most Likely", "Best Case"]

    assert normalize_primary_category("worst_case") == "commit"
    assert normalize_primary_category("commit") == "commit"
    assert normalize_primary_category("most_likely") == "most_likely"
    assert normalize_primary_category("best_case") == "best_case"

    for bad in ([], ["A", "B"], ["A", "B", "C", "D"], ["A", "", "C"], ["Same", "same", "Best"], 123):
        with pytest.raises(ValueError):
            validate_category_labels(bad)

