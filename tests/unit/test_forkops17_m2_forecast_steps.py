"""ForkOps 17 v4 · Milestone 2 (M2) Acceptance & Contract Suite for `sales_forecast@v1`.

Covers:
  - FR-PKG-101: Basic vs. Advanced `SALES_FORECAST_CONFIG_SCHEMA` tier & description annotations.
  - AC-PKG-1 / FR-PKG-501..502:
      * MECE 6+1 step decomposition (`scope`, `amount`, `forecast_category`, `rollup`,
        `win_probability`, `create_and_close`, `risk_flags`).
      * Partner boost 1.5x + strict 95% (0.95) win probability clamp.
      * Commit gate `downgrade_to` strictly isolated to Human Track (zero Model P50 leak).
      * Whale cap `$250K` shared cleanly across Human & Model Tracks.
      * SQL slot + YAML stacking precedence (`baseline -> sql_slot -> rule`).
      * Sequential Expected Value waterfall (`delta_expected_amount`) strictly separated from
        non-additive discrete quantile `median_delta` / `p50_delta`; P10/P50/P90 strictly derived.
      * Compact `calculation_trace` ONLY on altered steps; untouched deals have `[]`.
      * Viewer-safe `active_rules_summary` (strictly omits `query_ref` & `sql_preview` for Viewers).
      * Workspace Rulebook inheritance + `overrides_rulebook` tracking.
      * Headless payload strictly < 120 KB even with multiple active rules & slots.
      * Zero cross-package imports from `sales_analytics`.
  - AC-PKG-4 / FR-PKG-503..506:
      * Three-tier rule field classification (bitemporal vs. creation-immutable/firmographic
        `lead_source`/`companies.*` vs. mutable un-snapshotted `custom_fields.*`).
      * SQL slot AST gate: live `v_deals` fails closed with `backtest_unavailable_live_sql_slot`
        + plain-English explanation + suggested Claude prompt; point-in-time `v_deals_as_of`
        backtests cleanly across historical checkpoints with `cp_date`.
"""

from __future__ import annotations

import ast
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from packages.sales_forecast.engine import (
    SALES_FORECAST_CONFIG_SCHEMA,
    SALES_FORECAST_SLOT_SCHEMAS,
    SALES_FORECAST_STEPS,
    STEP_ALLOWED_ACTIONS,
    compute_ml_forecast,
    compute_sales_forecast,
)
from packages.sales_forecast.engine.backtest import compute_model_backtest
from packages.sales_forecast.engine.steps import extract_forecast_customizations

from forkops_core.mcp.demo_memory import DEMO_FAIRHARBOR_TEAM_ID, DemoMemoryReader
from forkops_core.mcp.executor import execute_package
from forkops_core.protocols import ActorContext

REPO_ROOT = Path(__file__).resolve().parents[2]
SF_ENGINE_DIR = REPO_ROOT / "packages" / "sales_forecast"
HEADLESS_BUDGET_BYTES = 120_000


class _ForecastM2StubReader:
    """Deterministic offline reader supporting deals, companies, history, snapshots, and 2-layer forecast store."""

    def __init__(
        self,
        *,
        deals: list[dict[str, Any]],
        reps: list[dict[str, Any]] | None = None,
        companies: list[dict[str, Any]] | None = None,
        history: list[dict[str, Any]] | None = None,
        snapshots: list[dict[str, Any]] | None = None,
        snapshot_deals: dict[str, list[dict[str, Any]]] | None = None,
        actor_role: str = "owner",
        actor_email: str = "vp@acme.test",
        row_scope: dict[str, str] | None = None,
        rulebook: dict[str, Any] | None = None,
        profile_overrides: dict[str, Any] | None = None,
        submissions: list[dict[str, Any]] | None = None,
        include_program: bool = False,
    ) -> None:
        self.team_id = uuid4()
        self.actor_role = actor_role
        self.actor_email = actor_email
        self.row_scope = row_scope or {}
        self.actor = ActorContext(
            team_id=self.team_id,
            actor_role=actor_role,  # type: ignore[arg-type]
            actor_email=actor_email,
            row_scope=self.row_scope,
            is_demo=False,
        )
        self._rulebook = rulebook
        self._profile_overrides = dict(profile_overrides or {})
        self.deal_property_history = list(history or [])
        self.backtest_snapshots = list(snapshots or [])
        self.backtest_snapshot_deals = dict(snapshot_deals or {})
        self._tables: dict[str, list[dict[str, Any]]] = {
            "deals": deals,
            "reps": reps
            or [
                {"hubspot_owner_id": "o1", "name": "Maya Chen", "email": "maya@acme.test"},
                {"hubspot_owner_id": "o2", "name": "Sam Ortiz", "email": "sam@acme.test"},
            ],
            "companies": companies
            or [
                {"hubspot_id": "c_saas", "name": "CloudCo", "industry": "SAAS", "numberofemployees": 350, "state_code": "CA"},
                {"hubspot_id": "c_mfg", "name": "SteelCo", "industry": "MANUFACTURING", "numberofemployees": 1200, "state_code": "OH"},
            ],
            "sync_state": [
                {"key": "hubspot.portal_id", "value": "88001122"},
                {"key": "hubspot.pipeline_id", "value": "default"},
                {"key": "workspace.timezone", "value": "America/Chicago"},
            ],
            "deal_property_history": list(history or []),
            "pipeline_stages": [
                {"pipeline_id": "default", "stage_id": "discovery", "stage_label": "Discovery", "stage_class": "open", "display_order": 1},
                {"pipeline_id": "default", "stage_id": "proposal", "stage_label": "Proposal", "stage_class": "open", "display_order": 2},
                {"pipeline_id": "default", "stage_id": "negotiation", "stage_label": "Negotiation", "stage_class": "open", "display_order": 3},
                {"pipeline_id": "default", "stage_id": "closedwon", "stage_label": "Closed won", "stage_class": "closed_won", "display_order": 4},
                {"pipeline_id": "default", "stage_id": "closedlost", "stage_label": "Closed lost", "stage_class": "closed_lost", "display_order": 5},
            ],
            "goals": [],
            "goal_targets": [],
            "goal_active": [],
            "goal_version_rows": [],
            "hubspot_goal_targets": [],
        }
        if include_program:
            self.forecast_programs = [
                {
                    "program_id": "prog_1",
                    "slug": "default",
                    "title": "Sales Forecast",
                    "pipeline_id": "default",
                    "cadence": "weekly",
                    "final_due_weekday": 2,
                    "final_due_time_local": "17:00",
                    "timezone": "America/Chicago",
                    "default_layer_offset_hours": 24,
                    "business_days_only": True,
                    "primary_call_category": "most_likely",
                    "hubspot_category_map": {
                        "commit": "commit",
                        "most_likely": "most_likely",
                        "bestcase": "best_case",
                        "best_case": "best_case",
                        "pipeline": "pipeline",
                        "omitted": "omitted",
                    },
                    "config": {},
                    "is_active": True,
                }
            ]
            self.forecast_hierarchy_nodes = [
                {
                    "node_id": "nid_vp",
                    "program_id": "prog_1",
                    "node_key": "vp_org",
                    "parent_node_id": None,
                    "parent_key": None,
                    "layer_depth": 0,
                    "layer_label": "VP",
                    "node_type": "rollup",
                    "display_name": "Dana VP",
                    "owner_email": "vp@acme.test",
                    "is_active": True,
                },
                {
                    "node_id": "nid_maya",
                    "program_id": "prog_1",
                    "node_key": "rep_maya",
                    "parent_node_id": "nid_vp",
                    "parent_key": "vp_org",
                    "layer_depth": 1,
                    "layer_label": "AE",
                    "node_type": "rep",
                    "display_name": "Maya Chen",
                    "owner_email": "maya@acme.test",
                    "is_active": True,
                },
                {
                    "node_id": "nid_sam",
                    "program_id": "prog_1",
                    "node_key": "rep_sam",
                    "parent_node_id": "nid_vp",
                    "parent_key": "vp_org",
                    "layer_depth": 1,
                    "layer_label": "AE",
                    "node_type": "rep",
                    "display_name": "Sam Ortiz",
                    "owner_email": "sam@acme.test",
                    "is_active": True,
                },
            ]
            self.forecast_cycles = [
                {
                    "cycle_id": "cyc_w47",
                    "program_id": "prog_1",
                    "fiscal_period": "FY27 Q4",
                    "cycle_key": "2026-W47",
                    "cycle_label": "Week 3",
                    "cycle_week_index": 3,
                    "final_due_at": "2026-11-18T23:00:00+00:00",
                    "status": "open",
                    "metadata": {},
                }
            ]
            self.forecast_submissions = list(submissions or [])

    def rows(self, table: str, **_kw: Any) -> list[dict[str, Any]]:
        return list(self._tables.get(table, ()))

    def semantic_profile(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "fiscal_year_start_month": 2,
            "revenue_field": "amount",
            "currency_code": "USD",
            "default_pipeline_id": "default",
            "version": 1,
        }
        base.update(self._profile_overrides)
        return base

    def rulebook(self) -> dict[str, Any] | None:
        return self._rulebook


def _seed_deals_and_history() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """10 historical closed deals (60% win rate + stage history) + 1 QTD won + 4 open Q4 deals."""
    deals: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []

    # 10 prior-quarter historical deals (6 won, 4 lost) with stage history
    for i in range(10):
        won = i < 6
        hid = f"hist_{i}"
        deals.append({
            "hubspot_id": hid,
            "dealname": f"Historical {i}",
            "amount": Decimal("50000"),
            "dealstage": "Closed won" if won else "Closed lost",
            "dealstage_id": "closedwon" if won else "closedlost",
            "pipeline_id": "default",
            "owner_email": "maya@acme.test" if i % 2 == 0 else "sam@acme.test",
            "owner_name": "Maya Chen" if i % 2 == 0 else "Sam Ortiz",
            "dealtype": "newbusiness",
            "segment": "Enterprise",
            "createdate": date(2026, 7, 1 + i),
            "closedate": date(2026, 8, 15 + i),
            "lead_source": "partner" if i < 4 else "inbound",
            "primary_company_id": "c_saas" if i % 2 == 0 else "c_mfg",
        })
        history.append({"hubspot_id": hid, "property_name": "dealstage", "value": "Proposal", "observed_at": date(2026, 7, 10 + i)})
        if i < 5:
            history.append({"hubspot_id": hid, "property_name": "dealstage", "value": "Negotiation", "observed_at": date(2026, 7, 25 + i)})
        history.append({"hubspot_id": hid, "property_name": "dealstage", "value": "Closed won" if won else "Closed lost", "observed_at": date(2026, 8, 15 + i)})

    # 1 QTD closed-won deal (FY27 Q4: Nov 1 2026 - Jan 31 2027)
    deals.append({
        "hubspot_id": "q4_won_1",
        "dealname": "Q4 Booked Alpha",
        "amount": Decimal("100000"),
        "dealstage": "Closed won",
        "dealstage_id": "closedwon",
        "pipeline_id": "default",
        "owner_email": "maya@acme.test",
        "owner_name": "Maya Chen",
        "dealtype": "newbusiness",
        "segment": "Enterprise",
        "createdate": date(2026, 10, 1),
        "closedate": date(2026, 11, 5),
        "lead_source": "inbound",
        "primary_company_id": "c_saas",
    })

    # 4 Q4 open deals exercising partner boost, high-prob clamp, whale cap, commit gate, and untouched deal
    deals.extend([
        {
            "hubspot_id": "d_partner",
            "dealname": "Partner Deal Beta",
            "amount": Decimal("100000"),
            "dealstage": "Proposal",
            "dealstage_id": "proposal",
            "pipeline_id": "default",
            "owner_email": "maya@acme.test",
            "owner_name": "Maya Chen",
            "dealtype": "newbusiness",
            "forecast_category": "most_likely",
            "segment": "Enterprise",
            "createdate": date(2026, 10, 15),
            "closedate": date(2026, 12, 20),
            "lead_source": "partner",
            "primary_company_id": "c_saas",
            "custom_fields": {"champion_confirmed": "yes"},
        },
        {
            "hubspot_id": "d_partner_high",
            "dealname": "Partner Late Stage Gamma",
            "amount": Decimal("80000"),
            "dealstage": "Negotiation",
            "dealstage_id": "negotiation",
            "pipeline_id": "default",
            "owner_email": "maya@acme.test",
            "owner_name": "Maya Chen",
            "dealtype": "newbusiness",
            "forecast_category": "commit",
            "segment": "Enterprise",
            "createdate": date(2026, 10, 10),
            "closedate": date(2026, 12, 10),
            "lead_source": "partner",
            "primary_company_id": "c_saas",
            "custom_fields": {"champion_confirmed": "yes"},
        },
        {
            "hubspot_id": "d_whale_stalled",
            "dealname": "Whale Stalled Commit Delta",
            "amount": Decimal("500000"),
            "dealstage": "Negotiation",
            "dealstage_id": "negotiation",
            "pipeline_id": "default",
            "owner_email": "sam@acme.test",
            "owner_name": "Sam Ortiz",
            "dealtype": "newbusiness",
            "forecast_category": "commit",
            "segment": "Enterprise",
            "createdate": date(2026, 8, 1),
            "closedate": date(2026, 12, 28),
            "lead_source": "outbound",
            "primary_company_id": "c_mfg",
            "custom_fields": {"champion_confirmed": "no"},
        },
        {
            "hubspot_id": "d_untouched",
            "dealname": "Clean Inbound Epsilon",
            "amount": Decimal("60000"),
            "dealstage": "Proposal",
            "dealstage_id": "proposal",
            "pipeline_id": "default",
            "owner_email": "sam@acme.test",
            "owner_name": "Sam Ortiz",
            "dealtype": "newbusiness",
            "forecast_category": "pipeline",
            "segment": "Mid-Market",
            "createdate": date(2026, 11, 1),
            "closedate": date(2026, 12, 29),
            "lead_source": "inbound",
            "primary_company_id": "c_mfg",
            "custom_fields": {"champion_confirmed": "yes"},
        },
        {
            "hubspot_id": "d_renewal",
            "dealname": "Renewal Excluded Zeta",
            "amount": Decimal("40000"),
            "dealstage": "Proposal",
            "dealstage_id": "proposal",
            "pipeline_id": "default",
            "owner_email": "sam@acme.test",
            "owner_name": "Sam Ortiz",
            "dealtype": "renewal",
            "forecast_category": "commit",
            "segment": "Enterprise",
            "createdate": date(2026, 10, 20),
            "closedate": date(2026, 12, 15),
            "lead_source": "inbound",
            "primary_company_id": "c_mfg",
        },
    ])
    # Give d_whale_stalled 45 days in Negotiation (triggering commit gate!) and d_partner 10 days
    history.extend([
        {"hubspot_id": "d_whale_stalled", "property_name": "dealstage", "value": "Negotiation", "observed_at": date(2026, 10, 4)},
        {"hubspot_id": "d_partner", "property_name": "dealstage", "value": "Proposal", "observed_at": date(2026, 11, 8)},
        {"hubspot_id": "d_partner_high", "property_name": "dealstage", "value": "Negotiation", "observed_at": date(2026, 11, 10)},
        {"hubspot_id": "d_untouched", "property_name": "dealstage", "value": "Proposal", "observed_at": date(2026, 11, 12)},
    ])
    return deals, history


def _docket_by_id(res: dict[str, Any]) -> dict[str, dict[str, Any]]:
    docket = next(o["rows"] for o in res["outputs"] if o["id"] == "deal_inspection_docket")
    return {str(r["hubspot_id"]): r for r in docket}


def _ml_preds_by_id(res: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = res["datasets"]["ml_deal_predictions"]["rows"]
    return {str(r["hubspot_id"]): r for r in rows}


# ── 1. FR-PKG-101: Basic vs. Advanced config_schema Tiers ────────────────────


def test_config_schema_basic_and_advanced_tiers_and_step_contracts():
    assert SALES_FORECAST_STEPS == (
        "scope",
        "amount",
        "forecast_category",
        "rollup",
        "win_probability",
        "create_and_close",
        "risk_flags",
    )
    assert set(STEP_ALLOWED_ACTIONS.keys()) == set(SALES_FORECAST_STEPS)
    assert set(SALES_FORECAST_SLOT_SCHEMAS.keys()) == set(SALES_FORECAST_STEPS)

    props = SALES_FORECAST_CONFIG_SCHEMA["properties"]
    basic_fields = []
    advanced_fields = []
    for key, spec in props.items():
        assert spec.get("tier") in {"basic", "advanced"}, f"{key} missing valid tier"
        assert isinstance(spec.get("description"), str) and len(spec["description"].strip()) >= 12, f"{key} missing plain-English description"
        if spec["tier"] == "basic":
            basic_fields.append(key)
        else:
            advanced_fields.append(key)
        if spec.get("type") == "object" and isinstance(spec.get("properties"), dict):
            for sub_k, sub_spec in spec["properties"].items():
                assert sub_spec.get("tier") in {"basic", "advanced"}, f"{key}.{sub_k} missing tier"
                assert isinstance(sub_spec.get("description"), str) and len(sub_spec["description"].strip()) >= 10

    assert 8 <= len(basic_fields) <= 12, f"Expected ~10 basic fields, got {len(basic_fields)}: {basic_fields}"
    assert len(advanced_fields) >= 20, f"Expected ~20+ advanced fields, got {len(advanced_fields)}"


# ── 2. AC-PKG-1: Partner Boost 1.5x + Strict 95% Clamp + Untouched Empty Trace


def test_ac_pkg_1_partner_boost_1_5x_95pct_clamp_and_untouched_empty_trace():
    deals, history = _seed_deals_and_history()
    reader = _ForecastM2StubReader(deals=deals, history=history)

    base_res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
    )
    assert base_res["diagnostics"]["base_comparison"]["has_customizations"] is False
    assert base_res["diagnostics"]["active_rules_summary"]["has_customizations"] is False
    for row in base_res["datasets"]["ml_deal_predictions"]["rows"]:
        assert row["calculation_trace"] == []

    base_preds = _ml_preds_by_id(base_res)
    p_partner_base = base_preds["d_partner"]["win_probability_pct"] / 100.0
    p_high_base = base_preds["d_partner_high"]["win_probability_pct"] / 100.0

    rules = [
        {
            "id": "partner_boost",
            "label": "Partner-sourced win-rate lift (1.5x)",
            "step": "win_probability",
            "enabled": True,
            "when": {"field": "lead_source", "op": "eq", "value": "partner"},
            "adjust": {"multiply": 1.5},
            "reason": "Partner referrals close at 1.5x historical conversion.",
            "owner": "vp@acme.test",
            "review_by": "2026-10-01",  # Past due relative to 2026-11-18 — advisory ONLY, must NOT disable!
        }
    ]
    res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=rules,
    )
    preds = _ml_preds_by_id(res)
    docket = _docket_by_id(res)

    # Partner deal boosted 1.5x (clamped at 0.95)
    expected_partner = min(0.95, p_partner_base * 1.5)
    assert preds["d_partner"]["win_probability_pct"] == pytest.approx(round(expected_partner * 100.0, 1), abs=0.2)

    # High-prob Negotiation partner deal (100% of Negotiation hist deals won -> EB ~0.80 * 1.5 = 1.20 -> clamped to 95.0%)
    assert p_high_base * 1.5 > 0.95
    assert preds["d_partner_high"]["win_probability_pct"] == 95.0

    # Untouched deal has EMPTY calculation_trace on BOTH ml_deal_predictions and deal_inspection_docket!
    assert preds["d_untouched"]["calculation_trace"] == []
    assert docket["d_untouched"]["calculation_trace"] == []

    # Altered deal has compact baseline -> rule trace
    trace_high = preds["d_partner_high"]["calculation_trace"]
    assert len(trace_high) == 2
    assert trace_high[0]["step"] == "win_probability"
    assert trace_high[0]["source"] == "baseline"
    assert trace_high[1]["source"] == "rule"
    assert trace_high[1]["rule_id"] == "partner_boost"
    assert trace_high[1]["after"] == 0.95

    # Review_by past due is strictly advisory (rule still fired, review_overdue=True)
    rule_sum = res["diagnostics"]["active_rules_summary"]["rules"][0]
    assert rule_sum["id"] == "partner_boost"
    assert rule_sum["review_overdue"] is True
    assert rule_sum["deals_affected"] == 2
    assert rule_sum["delta_expected_amount"] > 0

    # Hard MECE check: P50 reconciles strictly to closed_won + sum(amount * prob)
    brief = res["outputs"][0]["rows"][0]
    wf = res["diagnostics"]["rule_impacts"]
    assert wf["base_p50"] == base_res["outputs"][0]["rows"][0]["model_p50"]
    assert wf["final_p50"] == brief["model_p50"]
    assert wf["p50_delta"] == pytest.approx(wf["final_p50"] - wf["base_p50"], abs=0.02)
    assert wf["items"][0]["delta_expected_amount"] == pytest.approx(wf["total_delta_expected_amount"], abs=0.02)
    assert "median_delta" in wf


# ── 3. AC-PKG-1: Commit Gate Downgrade & Strict MECE Isolation ───────────────


def test_ac_pkg_1_commit_gate_downgrade_isolated_from_model_p50():
    deals, history = _seed_deals_and_history()
    reader = _ForecastM2StubReader(deals=deals, history=history, include_program=True)

    base_res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
    )
    base_brief = base_res["outputs"][0]["rows"][0]

    # Downgrade any Commit deal stalled > 30 days in stage to best_case, plus test no-upgrade on pipeline deal
    rules = [
        {
            "id": "commit_gate",
            "label": "Stalled Commit Gate (>30d -> Best Case)",
            "step": "forecast_category",
            "enabled": True,
            "when": {
                "all": [
                    {"field": "forecast_category", "op": "eq", "value": "commit"},
                    {"field": "days_in_stage", "op": "gt", "value": 30},
                ]
            },
            "adjust": {"downgrade_to": "best_case"},
            "reason": "Deals stalled >30d in stage cannot sit in Commit.",
            "owner": "vp@acme.test",
        },
        {
            "id": "no_upgrade_guard",
            "label": "Downgrade-only guard on pipeline deal",
            "step": "forecast_category",
            "enabled": True,
            "when": {"field": "hubspot_id", "op": "eq", "value": "d_untouched"},
            "adjust": {"downgrade_to": "best_case"},
            "reason": "Verify downgrade_to never upgrades pipeline -> best_case.",
            "owner": "vp@acme.test",
        },
    ]
    res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=rules,
    )
    brief = res["outputs"][0]["rows"][0]
    docket = _docket_by_id(res)

    # d_whale_stalled ($500K, 45d in stage, Commit) downgraded to best_case!
    assert docket["d_whale_stalled"]["hubspot_category"] == "best_case"
    assert docket["d_whale_stalled"]["calculation_trace"] == [
        {"step": "forecast_category", "source": "baseline", "label": "CRM category", "before": "commit", "after": "commit"},
        {"step": "forecast_category", "source": "rule", "rule_id": "commit_gate", "label": "Stalled Commit Gate (>30d -> Best Case)", "before": "commit", "after": "best_case"},
    ]

    # Human Commit drops by exactly $500K; Best Case unchanged (commit already flowed into best_case)
    assert brief["human_commit"] == pytest.approx(base_brief["human_commit"] - 500_000.0, abs=0.01)
    assert brief["human_best_case"] == pytest.approx(base_brief["human_best_case"], abs=0.01)

    # d_untouched was in `pipeline` -> downgrade_to("best_case") is a NO-OP (never upgrades!)
    assert docket["d_untouched"]["hubspot_category"] == "pipeline"
    assert docket["d_untouched"]["calculation_trace"] == []

    # HARD MECE CHECK: Model P10/P50/Median/P90 are 100% UNCHANGED ($0.00 difference)!
    assert brief["model_p50"] == base_brief["model_p50"]
    assert brief["model_p10"] == base_brief["model_p10"]
    assert brief["model_p90"] == base_brief["model_p90"]
    assert brief["model_median"] == base_brief["model_median"]

    # Category shifts reported cleanly in waterfall & active_rules_summary
    cat_item = next(it for it in res["diagnostics"]["rule_impacts"]["items"] if it["id"] == "commit_gate")
    assert cat_item["delta_expected_amount"] == 0.0
    assert cat_item["category_shifts"]["deals_shifted"] == 1
    assert cat_item["category_shifts"]["dollars_shifted"] == 500_000.0
    assert cat_item["category_shifts"]["commit_delta"] == -500_000.0


# ── 4. AC-PKG-1: Whale Cap Shared Across Human & Model Tracks ────────────────


def test_ac_pkg_1_whale_cap_shared_across_human_and_model():
    deals, history = _seed_deals_and_history()
    reader = _ForecastM2StubReader(deals=deals, history=history, include_program=True)

    base_res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
    )
    rules = [
        {
            "id": "whale_cap",
            "label": "Cap single-deal forecast credit at $250K",
            "step": "amount",
            "enabled": True,
            "when": {"field": "amount", "op": "gt", "value": 250000},
            "adjust": {"cap": 250000},
            "reason": "Prevent single whale deal from distorting quarter landing.",
            "owner": "vp@acme.test",
        }
    ]
    res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=rules,
    )
    brief = res["outputs"][0]["rows"][0]
    base_brief = base_res["outputs"][0]["rows"][0]
    docket = _docket_by_id(res)
    preds = _ml_preds_by_id(res)

    # Whale deal capped from $500K to $250K in BOTH Model & Human tracks!
    assert preds["d_whale_stalled"]["amount"] == 250_000.0
    assert docket["d_whale_stalled"]["amount"] == 250_000.0
    assert brief["model_open_pipeline"] == pytest.approx(base_brief["model_open_pipeline"] - 250_000.0, abs=0.01)
    assert brief["human_commit"] == pytest.approx(base_brief["human_commit"] - 250_000.0, abs=0.01)
    assert brief["model_p50"] < base_brief["model_p50"]

    # Trace on whale deal; untouched deal has empty trace
    assert docket["d_whale_stalled"]["calculation_trace"] == [
        {"step": "amount", "source": "baseline", "label": "CRM amount", "before": 500_000.0, "after": 500_000.0},
        {"step": "amount", "source": "rule", "rule_id": "whale_cap", "label": "Cap single-deal forecast credit at $250K", "before": 500_000.0, "after": 250_000.0},
    ]
    assert docket["d_untouched"]["calculation_trace"] == []


# ── 5. AC-PKG-1: SQL Slot + YAML Stacking Precedence ─────────────────────────


def test_ac_pkg_1_sql_slot_plus_yaml_stacking_precedence():
    deals, history = _seed_deals_and_history()
    reader = _ForecastM2StubReader(deals=deals, history=history)

    slot_results = {
        "win_probability": {
            "query_ref": "partner_base_probs",
            "sql": "SELECT hubspot_id, 0.50 AS win_probability, 'Custom SQL prior' AS reason FROM forkops_query.v_deals_as_of",
            "summary": "Custom SQL win-probability prior",
            "supports_point_in_time": True,
            "rows": [
                {"hubspot_id": "d_partner", "win_probability": 0.50, "reason": "Custom SQL prior"},
            ],
        },
        "amount": {
            "query_ref": "custom_arr_amounts",
            "sql": "SELECT hubspot_id, 400000 AS forecast_amount FROM forkops_query.v_deals_as_of",
            "summary": "Custom ARR valuation slot",
            "supports_point_in_time": True,
            "rows": [
                {"hubspot_id": "d_whale_stalled", "forecast_amount": 400000, "reason": "ARR-adjusted valuation"},
            ],
        },
    }
    rules = [
        {
            "id": "whale_cap",
            "label": "Whale cap $250K",
            "step": "amount",
            "enabled": True,
            "when": {"field": "amount", "op": "gt", "value": 250000},
            "adjust": {"cap": 250000},
            "reason": "Cap large deals at $250K.",
            "owner": "vp@acme.test",
        },
        {
            "id": "partner_boost",
            "label": "Partner 1.5x lift",
            "step": "win_probability",
            "enabled": True,
            "when": {"field": "hubspot_id", "op": "eq", "value": "d_partner"},
            "adjust": {"multiply": 1.5},
            "reason": "Stack 1.5x partner boost on top of SQL baseline.",
            "owner": "vp@acme.test",
        },
    ]

    res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=rules,
        slot_results=slot_results,
    )
    preds = _ml_preds_by_id(res)

    # d_partner: SQL slot set baseline to 0.50, THEN YAML rule multiplied by 1.5 -> 0.75 (75.0%)!
    assert preds["d_partner"]["win_probability_pct"] == 75.0
    wp_trace = preds["d_partner"]["calculation_trace"]
    assert [e["source"] for e in wp_trace] == ["baseline", "sql_slot", "rule"]
    assert wp_trace[1]["after"] == 0.5
    assert wp_trace[2]["before"] == 0.5
    assert wp_trace[2]["after"] == 0.75
    assert wp_trace[2]["rule_id"] == "partner_boost"

    # d_whale_stalled: SQL slot set baseline $500K -> $400K, THEN YAML whale_cap capped to $250K!
    assert preds["d_whale_stalled"]["amount"] == 250_000.0
    amt_trace = preds["d_whale_stalled"]["calculation_trace"]
    assert [e["source"] for e in amt_trace] == ["baseline", "sql_slot", "rule"]
    assert amt_trace[0]["before"] == 500_000.0
    assert amt_trace[1]["after"] == 400_000.0
    assert amt_trace[2]["before"] == 400_000.0
    assert amt_trace[2]["after"] == 250_000.0

    # Sequential EV waterfall telescopes EXACTLY from base_expected_amount to final_expected_amount!
    wf = res["diagnostics"]["rule_impacts"]
    sum_deltas = sum((it["delta_expected_amount"] or 0.0) for it in wf["items"])
    assert sum_deltas == pytest.approx(wf["total_delta_expected_amount"], abs=0.05)


# ── 6. Full 6+1 Pipeline: scope, rollup, create_and_close, risk_flags ────────


def test_all_seven_mece_steps_end_to_end_and_risk_flags_never_alter_dollars():
    deals, history = _seed_deals_and_history()
    submissions = [
        {
            "submission_id": "s1",
            "cycle_id": "cyc_w47",
            "node_id": "nid_vp",
            "node_key": "vp_org",
            "version": 1,
            "is_current": True,
            "submitted_by_email": "vp@acme.test",
            "submitted_at": "2026-11-18T15:00:00+00:00",
            "closed_won_qtd": 100000,
            "commit_amount": 400000,
            "most_likely_amount": 500000,
            "best_case_amount": 600000,
            "source": "human_mcp",
            "rationale": "VP initial call",
        }
    ]
    reader = _ForecastM2StubReader(deals=deals, history=history, include_program=True, submissions=submissions)

    rules_without_flags = [
        {
            "id": "excl_renewals",
            "label": "Exclude renewals from new-business forecast",
            "step": "scope",
            "enabled": True,
            "when": {"field": "dealtype", "op": "eq", "value": "renewal"},
            "adjust": {"exclude": True},
            "reason": "Renewals tracked separately.",
            "owner": "vp@acme.test",
        },
        {
            "id": "vp_haircut",
            "label": "10% historical VP optimism haircut",
            "step": "rollup",
            "enabled": True,
            "when": {"field": "layer_label", "op": "eq", "value": "VP"},
            "adjust": {"haircut_pct": 10},
            "reason": "Trailing 4-quarter VP bias is +10%.",
            "owner": "vp@acme.test",
        },
        {
            "id": "vp_bias",
            "label": "-5% end-of-year bias adjustment",
            "step": "rollup",
            "enabled": True,
            "when": {"field": "node_key", "op": "eq", "value": "vp_org"},
            "adjust": {"bias_adjust": -5},
            "reason": "Holiday freeze adjustment.",
            "owner": "vp@acme.test",
        },
        {
            "id": "cc_set",
            "label": "Set create-and-close yield to $40K",
            "step": "create_and_close",
            "enabled": True,
            "when": {"field": "fiscal_period", "op": "eq", "value": "FY27 Q4"},
            "adjust": {"set": 40000},
            "reason": "Inbound promo expected to close $40K in-quarter.",
            "owner": "vp@acme.test",
        },
    ]
    res_no_flags = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=rules_without_flags,
    )

    risk_flag_rule = {
        "id": "no_champion_flag",
        "label": "Missing Executive Champion",
        "step": "risk_flags",
        "enabled": True,
        "when": {"field": "custom_fields.champion_confirmed", "op": "eq", "value": "no"},
        "adjust": {"flag": {"severity": "high", "category": "de_risk", "message": "Confirm executive champion before lock."}},
        "reason": "Deals without a confirmed champion slip 3x more often.",
        "owner": "vp@acme.test",
    }
    risk_slot = {
        "risk_flags": {
            "query_ref": "legal_bottleneck_flags",
            "sql": "SELECT hubspot_id, 'de_risk' AS category, 'critical' AS severity, 'Legal review overdue' AS title, 'MSA pending 14d' AS detail FROM forkops_query.v_deals_as_of",
            "summary": "Deals stuck in legal review",
            "supports_point_in_time": False,
            "rows": [
                {
                    "hubspot_id": "d_partner",
                    "category": "de_risk",
                    "severity": "critical",
                    "title": "Legal review overdue",
                    "detail": "MSA pending 14d",
                }
            ],
        }
    }
    res_with_flags = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=[*rules_without_flags, risk_flag_rule],
        slot_results=risk_slot,
    )

    brief_no = res_no_flags["outputs"][0]["rows"][0]
    brief_yes = res_with_flags["outputs"][0]["rows"][0]

    # Step 1 (`scope`): renewal deal excluded!
    preds_yes = _ml_preds_by_id(res_with_flags)
    assert "d_renewal" not in preds_yes

    # Step 4 (`rollup`): $500K -> 10% haircut ($450K) -> -5% bias_adjust ($427.5K)!
    assert brief_yes["human_call"] == 427_500.0
    bc = res_with_flags["diagnostics"]["base_comparison"]
    assert bc["base_human_call"] == 500_000.0
    assert bc["custom_human_call"] == 427_500.0
    assert bc["human_call_delta_vs_base"] == -72_500.0

    # Step 6 (`create_and_close`): set to $40K!
    assert brief_yes["model_create_and_close_est"] == 40_000.0
    assert brief_yes["model_composite_p50"] == pytest.approx(brief_yes["model_p50"] + 40_000.0, abs=0.01)

    # Step 7 (`risk_flags`): Alerts surfaced on deals AND NEVER alter ANY dollar metric!
    assert brief_yes["model_p50"] == brief_no["model_p50"]
    assert brief_yes["model_composite_p50"] == brief_no["model_composite_p50"]
    assert brief_yes["model_p10"] == brief_no["model_p10"]
    assert brief_yes["model_p90"] == brief_no["model_p90"]
    assert brief_yes["human_call"] == brief_no["human_call"]

    docket_yes = _docket_by_id(res_with_flags)
    assert any(f["rule_id"] == "no_champion_flag" for f in docket_yes["d_whale_stalled"].get("custom_risk_flags", ()))
    assert any(f["source"] == "sql_slot" and f["title"] == "Legal review overdue" for f in docket_yes["d_partner"].get("custom_risk_flags", ()))


# ── 7. Viewer-Safe active_rules_summary & Rulebook Overrides ─────────────────


def test_viewer_safe_active_rules_summary_redacts_raw_sql_and_tracks_rulebook():
    deals, history = _seed_deals_and_history()
    raw_sql_secret = "SELECT hubspot_id, 0.72 AS win_probability FROM forkops_query.v_deals_as_of WHERE amount > 12345"
    rulebook = {
        "version": 3,
        "profile": {"revenue_field": "amount", "fiscal_year_start_month": 2},
        "shared_rules": [
            {
                "id": "rb_excl_renewals",
                "label": "Company-wide exclude renewals",
                "step": "scope",
                "enabled": True,
                "when": {"field": "dealtype", "op": "eq", "value": "renewal"},
                "adjust": {"exclude": True},
                "reason": "Rulebook standard: new business only.",
                "owner": "revops@acme.test",
            },
            {
                "id": "rb_cap_default",
                "label": "Company-wide $400K cap",
                "step": "amount",
                "enabled": True,
                "when": {"field": "amount", "op": "gt", "value": 400000},
                "adjust": {"cap": 400000},
                "reason": "Default enterprise cap.",
                "owner": "revops@acme.test",
            },
        ],
    }
    slot_results = {
        "win_probability": {
            "query_ref": "secret_prob_sql",
            "sql": raw_sql_secret,
            "summary": "Custom propensity model by segment",
            "supports_point_in_time": True,
            "rows": [{"hubspot_id": "d_partner", "win_probability": 0.72}],
        }
    }
    # Package overrides rb_cap_default with its own cap
    pkg_rules = [
        {
            "id": "rb_cap_default",
            "label": "Regional $300K cap override",
            "step": "amount",
            "enabled": True,
            "when": {"field": "amount", "op": "gt", "value": 300000},
            "adjust": {"cap": 300000},
            "reason": "Tighter regional cap.",
            "owner": "vp@acme.test",
        }
    ]

    owner_reader = _ForecastM2StubReader(deals=deals, history=history, actor_role="owner", rulebook=rulebook)
    viewer_reader = _ForecastM2StubReader(
        deals=deals,
        history=history,
        actor_role="viewer",
        actor_email="maya@acme.test",
        row_scope={"owner_email": "maya@acme.test"},
        rulebook=rulebook,
    )

    owner_res = compute_sales_forecast(
        owner_reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=pkg_rules,
        slot_results=slot_results,
    )
    viewer_res = compute_sales_forecast(
        viewer_reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=pkg_rules,
        slot_results=slot_results,
    )

    # Rulebook inheritance & override provenance
    ov_rb = owner_res["diagnostics"]["overrides_rulebook"]
    assert ov_rb["rulebook_version"] == 3
    assert ov_rb["overrides_rulebook"] is True
    assert ov_rb["inherited_shared_rule_ids"] == ["rb_excl_renewals"]
    assert ov_rb["overridden_rule_ids"] == ["rb_cap_default"]

    # Owner receives query_ref & sql_preview
    owner_slot = owner_res["diagnostics"]["active_rules_summary"]["slots"][0]
    assert owner_slot["query_ref"] == "secret_prob_sql"
    assert "SELECT hubspot_id" in owner_slot["sql_preview"]

    # Viewer receives plain-English summary ONLY — ZERO query_ref, ZERO sql_preview, ZERO raw SQL anywhere!
    viewer_slot = viewer_res["diagnostics"]["active_rules_summary"]["slots"][0]
    assert viewer_slot["summary"] == "Custom propensity model by segment"
    assert "query_ref" not in viewer_slot
    assert "sql_preview" not in viewer_slot
    serialized_viewer = json.dumps(viewer_res, default=str)
    assert "secret_prob_sql" not in serialized_viewer
    assert "12345" not in serialized_viewer


# ── 8. AC-PKG-4: Honest Bitemporal Backtesting (AST Gate + 3-Tier Fields) ────


def _seed_backtest_reader():
    """Seed Q2 historical snapshot + training deals so backtesting FY27 Q2 at Day 18 works offline."""
    deals: list[dict[str, Any]] = []
    # 8 training deals closed in Q1 FY27 (Feb-Apr 2026) — strictly before Q2 checkpoint (May 18 2026)
    for i in range(8):
        won = i < 4  # 50% baseline win rate
        deals.append({
            "hubspot_id": f"train_{i}",
            "dealname": f"Train {i}",
            "amount": Decimal("50000"),
            "dealstage": "Closed won" if won else "Closed lost",
            "pipeline_id": "default",
            "owner_email": "maya@acme.test",
            "createdate": date(2026, 2, 1 + i),
            "closedate": date(2026, 3, 10 + i),
        })
    # Q2 FY27 (May 1 - Jul 31 2026) actual closed-won deals (created before May 18)
    deals.extend([
        {
            "hubspot_id": "q2_partner_deal",
            "dealname": "Q2 Partner Winner",
            "amount": Decimal("100000"),
            "dealstage": "Closed won",
            "pipeline_id": "default",
            "owner_email": "maya@acme.test",
            "createdate": date(2026, 5, 2),
            "closedate": date(2026, 7, 15),
            "lead_source": "partner",
            "primary_company_id": "c_saas",
            "custom_fields": {"champion_confirmed": "yes"},
        },
        {
            "hubspot_id": "q2_inbound_deal",
            "dealname": "Q2 Inbound Loser",
            "amount": Decimal("100000"),
            "dealstage": "Closed lost",
            "pipeline_id": "default",
            "owner_email": "sam@acme.test",
            "createdate": date(2026, 5, 3),
            "closedate": date(2026, 7, 20),
            "lead_source": "inbound",
            "primary_company_id": "c_mfg",
            "custom_fields": {"champion_confirmed": "no"},
        },
    ])
    # Point-in-time snapshot taken May 18 2026 (Day 18 of Q2 FY27) — both Q2 deals are open!
    snapshots = [{"snapshot_id": "snap_q2", "taken_at": datetime(2026, 5, 18, 12, 0, tzinfo=UTC), "is_demo": False}]
    snapshot_deals = {
        "snap_q2": [
            {
                "hubspot_id": "q2_partner_deal",
                "dealname": "Q2 Partner Winner",
                "amount": Decimal("100000"),
                "dealstage": "Proposal",
                "pipeline_id": "default",
                "owner_email": "maya@acme.test",
                "createdate": date(2026, 5, 2),
                "closedate": date(2026, 7, 25),
            },
            {
                "hubspot_id": "q2_inbound_deal",
                "dealname": "Q2 Inbound Loser",
                "amount": Decimal("100000"),
                "dealstage": "Proposal",
                "pipeline_id": "default",
                "owner_email": "sam@acme.test",
                "createdate": date(2026, 5, 3),
                "closedate": date(2026, 7, 25),
            },
        ]
    }
    reader = _ForecastM2StubReader(deals=deals, snapshots=snapshots, snapshot_deals=snapshot_deals)
    return reader, deals


def test_ac_pkg_4_live_v_deals_sql_slot_fails_closed():
    reader, deals = _seed_backtest_reader()
    cust = extract_forecast_customizations(
        reader,
        config={},
        profile=reader.semantic_profile(),
        as_of_date=date(2026, 8, 18),
        slot_results={
            "win_probability": {
                "query_ref": "live_prob_slot",
                "sql": "SELECT hubspot_id, 0.75 AS win_probability FROM forkops_query.v_deals WHERE is_open = true",
                "rows": [{"hubspot_id": "q2_partner_deal", "win_probability": 0.75}],
            }
        },
    )
    bt = compute_model_backtest(
        reader,
        all_deals=deals,
        history_rows=[],
        stage_map={},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 8, 18),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
        customizations=cust,
    )
    assert bt["status"] == "backtest_unavailable_live_sql_slot"
    assert bt["basis"] == "live_sql_slot_blocked"
    assert bt["rows"] == []
    assert bt["quarters_evaluated"] == 0
    assert bt["live_sql_slots"] == ["win_probability"]
    assert bt["explanation"] and "v_deals_as_of" in bt["explanation"]
    assert bt["suggested_prompt"] and "v_deals_as_of" in bt["suggested_prompt"]

    # Also verify via compute_ml_forecast diagnostics.backtest_status!
    ml_res = compute_ml_forecast(
        reader,
        as_of="2026-08-18",
        params={"period": "FY27 Q3"},
        config={"backtest_quarters": 1},
        customizations=cust,
    )
    bt_diag = ml_res["diagnostics"]["backtest_status"]
    assert bt_diag["status"] == "backtest_unavailable_live_sql_slot"
    assert bt_diag["live_sql_slots"] == ["win_probability"]
    assert bt_diag["suggested_prompt"]


def test_ac_pkg_4_three_tier_field_classification_and_v_deals_as_of_backtest():
    reader, deals = _seed_backtest_reader()
    companies_by_id = {c["hubspot_id"]: c for c in reader.rows("companies")}

    # Baseline backtest (no rules)
    bt_base = compute_model_backtest(
        reader,
        all_deals=deals,
        history_rows=[],
        stage_map={},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 8, 18),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
        companies_by_id=companies_by_id,
    )
    assert bt_base["status"] == "ok"
    assert bt_base["uses_static_deal_attributes"] is False
    assert bt_base["approximate_field_not_snapshotted"] is False
    base_pred_p50 = bt_base["rows"][0]["predicted_p50"]

    # Tier 2: Creation-immutable (`lead_source`) & firmographic (`companies.industry`) rule evaluates cleanly!
    cust_tier2 = extract_forecast_customizations(
        reader,
        config={},
        profile=reader.semantic_profile(),
        as_of_date=date(2026, 8, 18),
        rules=[
            {
                "id": "partner_saas_boost",
                "label": "Partner + SaaS 1.5x lift",
                "step": "win_probability",
                "enabled": True,
                "when": {
                    "all": [
                        {"field": "lead_source", "op": "eq", "value": "partner"},
                        {"field": "companies.industry", "op": "eq", "value": "SAAS"},
                    ]
                },
                "adjust": {"multiply": 1.5},
                "reason": "Partner SaaS cohort converts 1.5x higher.",
                "owner": "vp@acme.test",
            }
        ],
    )
    bt_tier2 = compute_model_backtest(
        reader,
        all_deals=deals,
        history_rows=[],
        stage_map={},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 8, 18),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
        customizations=cust_tier2,
        companies_by_id=companies_by_id,
    )
    assert bt_tier2["status"] == "ok"
    assert bt_tier2["uses_static_deal_attributes"] is True
    assert bt_tier2["static_fields"] == ["companies.industry", "lead_source"]
    assert bt_tier2["approximate_field_not_snapshotted"] is False
    # Rule actually boosted q2_partner_deal in the historical checkpoint!
    assert bt_tier2["rows"][0]["predicted_p50"] > base_pred_p50

    # Tier 3: Mutable un-snapshotted custom field flags `approximate_field_not_snapshotted`!
    cust_tier3 = extract_forecast_customizations(
        reader,
        config={},
        profile=reader.semantic_profile(),
        as_of_date=date(2026, 8, 18),
        rules=[
            {
                "id": "champion_boost",
                "label": "Confirmed champion lift",
                "step": "win_probability",
                "enabled": True,
                "when": {"field": "custom_fields.champion_confirmed", "op": "eq", "value": "yes"},
                "adjust": {"multiply": 1.2},
                "reason": "Deals with confirmed champion win more.",
                "owner": "vp@acme.test",
            }
        ],
    )
    bt_tier3 = compute_model_backtest(
        reader,
        all_deals=deals,
        history_rows=[],
        stage_map={},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 8, 18),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
        customizations=cust_tier3,
        companies_by_id=companies_by_id,
    )
    assert bt_tier3["status"] == "ok"
    assert bt_tier3["approximate_field_not_snapshotted"] is True
    assert bt_tier3["un_snapshotted_fields"] == ["custom_fields.champion_confirmed"]
    assert bt_tier3["explanation"] and "Approximate backtest" in bt_tier3["explanation"]

    # Point-in-time `v_deals_as_of` SQL slot executes cleanly at historical checkpoint date!
    called_dates: list[date] = []

    def _pit_slot_executor(slot, cp_date: date):
        called_dates.append(cp_date)
        return [{"hubspot_id": "q2_partner_deal", "win_probability": 0.90}]

    cust_pit_slot = extract_forecast_customizations(
        reader,
        config={},
        profile=reader.semantic_profile(),
        as_of_date=date(2026, 8, 18),
        slot_results={
            "win_probability": {
                "query_ref": "pit_prob_slot",
                "sql": "SELECT hubspot_id, 0.90 AS win_probability FROM forkops_query.v_deals_as_of WHERE is_open = true",
                "rows": [{"hubspot_id": "q2_partner_deal", "win_probability": 0.90}],
            }
        },
    )
    bt_pit = compute_model_backtest(
        reader,
        all_deals=deals,
        history_rows=[],
        stage_map={},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 8, 18),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
        customizations=cust_pit_slot,
        companies_by_id=companies_by_id,
        slot_executor=_pit_slot_executor,
    )
    assert bt_pit["status"] == "ok"
    assert bt_pit["point_in_time_sql_slots"] == ["win_probability"]
    assert bt_pit["live_sql_slots"] == []
    assert called_dates == [date(2026, 5, 18)]
    assert bt_pit["rows"][0]["predicted_p50"] > base_pred_p50
    assert bt_pit["rows"][0]["basis"] == "v_deals_as_of"


# ── 9. Headless Payload Budget (< 120 KB) & Zero Cross-Package Imports ───────


def test_headless_payload_under_120kb_with_active_rules_and_slots():
    reader = DemoMemoryReader(
        actor=ActorContext(
            team_id=DEMO_FAIRHARBOR_TEAM_ID,
            actor_role="owner",
            is_demo=True,
        )
    )
    rules = [
        {
            "id": "whale_cap",
            "label": "Whale cap $150K",
            "step": "amount",
            "enabled": True,
            "when": {"field": "amount", "op": "gt", "value": 150000},
            "adjust": {"cap": 150000},
            "reason": "Cap large deals.",
            "owner": "vp@fairharbor.example",
        },
        {
            "id": "stage_boost",
            "label": "Negotiation lift 1.15x",
            "step": "win_probability",
            "enabled": True,
            "when": {"field": "dealstage", "op": "eq", "value": "Negotiation"},
            "adjust": {"multiply": 1.15},
            "reason": "Strong late-stage conversion.",
            "owner": "vp@fairharbor.example",
        },
        {
            "id": "commit_gate",
            "label": "Stalled commit downgrade",
            "step": "forecast_category",
            "enabled": True,
            "when": {"field": "days_in_stage", "op": "gt", "value": 25},
            "adjust": {"downgrade_to": "best_case"},
            "reason": "Stalled commits move to Best Case.",
            "owner": "vp@fairharbor.example",
        },
        {
            "id": "risk_alert",
            "label": "Large deal inspection flag",
            "step": "risk_flags",
            "enabled": True,
            "when": {"field": "amount", "op": "gte", "value": 100000},
            "adjust": {"flag": {"severity": "high", "category": "de_risk", "message": "Verify CFO approval."}},
            "reason": "Executive sponsor required.",
            "owner": "vp@fairharbor.example",
        },
    ]

    res = compute_sales_forecast(reader, as_of="2026-11-18", rules=rules)
    encoded_direct = len(json.dumps(res, default=str).encode("utf-8"))
    assert encoded_direct < HEADLESS_BUDGET_BYTES, f"Direct payload {encoded_direct} B >= {HEADLESS_BUDGET_BYTES} B"

    # Also verify full execute_package(include_ui=False) budget on stock package
    hl = execute_package(reader, package="sales_forecast", include_ui=False)
    encoded_hl = len(json.dumps(hl["structured_content"], default=str).encode("utf-8"))
    assert encoded_hl < HEADLESS_BUDGET_BYTES, f"Headless execute_package {encoded_hl} B >= {HEADLESS_BUDGET_BYTES} B"
    assert hl["structured_content"]["diagnostics"]["base_comparison"]["has_customizations"] is False


def test_slot_execution_result_duck_typing_and_create_and_close_and_rollup_slot_stacking():
    """Verify M1 SlotExecutionResult-shaped objects stack with YAML on rollup & create_and_close and feed AST gate."""
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class _FakeSlotResult:
        slot_name: str
        query_ref: str
        rows: tuple[dict[str, Any], ...]
        columns: tuple[str, ...]
        column_types: tuple[str, ...]
        views_referenced: tuple[str, ...] = ()
        point_in_time_compatible: bool = True

    deals, history = _seed_deals_and_history()
    reader = _ForecastM2StubReader(deals=deals, history=history, include_program=True)

    slot_results = {
        "rollup": _FakeSlotResult(
            slot_name="rollup",
            query_ref="vp_override_slot",
            rows=({"node_id": "nid_vp", "adjusted_call": 600_000, "note": "Exec model floor"},),
            columns=("node_id", "adjusted_call", "note"),
            column_types=("text", "numeric", "text"),
            views_referenced=(),
            point_in_time_compatible=False,
        ),
        "create_and_close": _FakeSlotResult(
            slot_name="create_and_close",
            query_ref="cc_kernel_slot",
            rows=({"period_key": "FY27 Q4", "expected_amount": 100_000, "p10": 60_000, "p50": 100_000, "p90": 150_000},),
            columns=("period_key", "expected_amount", "p10", "p50", "p90"),
            column_types=("text", "numeric", "numeric", "numeric", "numeric"),
            views_referenced=("v_deals_as_of",),
            point_in_time_compatible=True,
        ),
    }
    rules = [
        {
            "id": "vp_haircut_10",
            "label": "10% haircut on top of SQL rollup baseline",
            "step": "rollup",
            "enabled": True,
            "when": {"field": "node_key", "op": "eq", "value": "vp_org"},
            "adjust": {"haircut_pct": 10},
            "reason": "Stack YAML haircut on top of SQL slot baseline.",
            "owner": "vp@acme.test",
        },
        {
            "id": "cc_scale_80",
            "label": "Conservative 0.8x on create-and-close",
            "step": "create_and_close",
            "enabled": True,
            "when": {"field": "period_key", "op": "eq", "value": "FY27 Q4"},
            "adjust": {"multiply": 0.8},
            "reason": "Q4 holiday slowdown.",
            "owner": "vp@acme.test",
        },
    ]

    res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=rules,
        slot_results=slot_results,
    )
    brief = res["outputs"][0]["rows"][0]
    # Rollup: SQL slot set nid_vp -> $600K, then YAML haircut_pct=10 -> $540K!
    assert brief["human_call"] == 540_000.0
    # Create-and-close: SQL slot set $100K, then YAML multiply=0.8 -> $80K!
    assert brief["model_create_and_close_est"] == 80_000.0

    # Also verify `disable: true` zeros create_and_close cleanly
    res_disabled = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rules=[{
            "id": "disable_cc",
            "label": "Disable create-and-close",
            "step": "create_and_close",
            "enabled": True,
            "when": {"field": "period_key", "op": "eq", "value": "FY27 Q4"},
            "adjust": {"disable": True},
            "reason": "Late in quarter.",
            "owner": "vp@acme.test",
        }],
        slot_results={"create_and_close": slot_results["create_and_close"]},
    )
    assert res_disabled["outputs"][0]["rows"][0]["model_create_and_close_est"] == 0.0

    # Verify M1 SlotExecutionResult with views_referenced=("v_deals",) fails backtest closed!
    bt_reader, bt_deals = _seed_backtest_reader()
    live_slot_obj = _FakeSlotResult(
        slot_name="win_probability",
        query_ref="live_view_slot",
        rows=({"hubspot_id": "q2_partner_deal", "win_probability": 0.75},),
        columns=("hubspot_id", "win_probability"),
        column_types=("text", "numeric"),
        views_referenced=("v_deals",),
        point_in_time_compatible=False,
    )
    cust_live = extract_forecast_customizations(
        bt_reader,
        config={},
        profile=bt_reader.semantic_profile(),
        as_of_date=date(2026, 8, 18),
        slot_results={"win_probability": live_slot_obj},
    )
    bt = compute_model_backtest(
        bt_reader,
        all_deals=bt_deals,
        history_rows=[],
        stage_map={},
        current_fq="FY27 Q3",
        as_of_date=date(2026, 8, 18),
        fy_start_month=2,
        selected_pipeline="default",
        config={},
        backtest_quarters=1,
        customizations=cust_live,
    )
    assert bt["status"] == "backtest_unavailable_live_sql_slot"
    assert bt["live_sql_slots"] == ["win_probability"]


def test_scope_include_rule_never_bypasses_viewer_row_scope():
    """Security invariant: YAML `scope: include` rules can NEVER pull another rep's deal across `row_scope`."""
    deals, history = _seed_deals_and_history()
    maya_viewer = _ForecastM2StubReader(
        deals=deals,
        history=history,
        actor_role="viewer",
        actor_email="maya@acme.test",
        row_scope={"owner_email": "maya@acme.test"},
    )
    # Malicious/broad include rule attempting to include Sam's $500K whale deal
    rules = [
        {
            "id": "try_include_sam_whale",
            "label": "Attempt to include whale",
            "step": "scope",
            "enabled": True,
            "when": {"field": "hubspot_id", "op": "eq", "value": "d_whale_stalled"},
            "adjust": {"include": True},
            "reason": "Security boundary test.",
            "owner": "vp@acme.test",
        }
    ]
    res = compute_sales_forecast(
        maya_viewer,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        row_scope={"owner_email": "maya@acme.test"},
        config={"backtest_quarters": 0},
        rules=rules,
    )
    preds = _ml_preds_by_id(res)
    docket = _docket_by_id(res)
    assert "d_whale_stalled" not in preds
    assert "d_whale_stalled" not in docket
    assert all(r["owner_email"] == "maya@acme.test" for r in docket.values())


def test_zero_cross_package_imports_from_sales_analytics():
    """Verify `packages/sales_forecast/` has ZERO private imports from `sales_analytics`."""
    offenders: list[str] = []
    for py_file in sorted(SF_ENGINE_DIR.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "sales_analytics" in alias.name:
                        offenders.append(f"{py_file.relative_to(REPO_ROOT)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "sales_analytics" in mod:
                    offenders.append(f"{py_file.relative_to(REPO_ROOT)}: from {mod} import ...")
    assert offenders == [], f"Cross-package imports found: {offenders}"


# ── 11. M2 + M3 Integration: Rulebook `shared_rules` Must Never Double-Apply ─


def test_rulebook_shared_rules_not_double_applied_with_m3_project_engine_deals(monkeypatch):
    """When `project_engine_deals` supports M3 `apply_shared_rules=True`, sales_forecast MUST pass
    `apply_shared_rules=False` everywhere so Rulebook `scope`/`amount` rules apply exactly once
    inside MECE Steps 1–2 with accurate baseline trace and `disabled_rulebook_rules` semantics."""
    from forkops_core.packages import engine_helpers as eh

    orig_project = eh.project_engine_deals
    observed_flags: list[bool] = []

    def _m3_style_project_engine_deals(
        deals,
        *,
        reader,
        profile,
        selected_pipeline,
        config,
        row_scope,
        allowed_deal_ids=None,
        apply_shared_rules: bool = True,
    ):
        observed_flags.append(apply_shared_rules)
        base_kwargs = {
            "reader": reader,
            "profile": profile,
            "selected_pipeline": selected_pipeline,
            "config": config,
            "row_scope": row_scope,
            "allowed_deal_ids": allowed_deal_ids,
        }
        import inspect

        if "apply_shared_rules" in inspect.signature(orig_project).parameters:
            base_kwargs["apply_shared_rules"] = False
        projected = orig_project(deals, **base_kwargs)
        # Simulate M3's default shared_rules evaluation when caller forgets `apply_shared_rules=False`
        if apply_shared_rules and profile.get("shared_rules"):
            mutated = []
            for d in projected:
                copy_d = dict(d)
                if copy_d.get("dealtype") == "renewal":
                    continue
                if copy_d.get("hubspot_id") == "d_partner":
                    copy_d["amount"] = float(copy_d["amount"]) * 0.5
                mutated.append(copy_d)
            return mutated
        return projected

    monkeypatch.setattr(eh, "project_engine_deals", _m3_style_project_engine_deals)

    deals, history = _seed_deals_and_history()
    shared_rules = [
        {
            "id": "rb_excl_renewal",
            "label": "Exclude renewals company-wide",
            "step": "scope",
            "enabled": True,
            "when": {"field": "dealtype", "op": "eq", "value": "renewal"},
            "adjust": {"exclude": True},
            "reason": "Renewals live in CS forecast.",
            "owner": "revops@acme.test",
        },
        {
            "id": "rb_half_partner",
            "label": "50% partner net revenue split",
            "step": "amount",
            "enabled": True,
            "when": {"field": "hubspot_id", "op": "eq", "value": "d_partner"},
            "adjust": {"multiply": 0.5},
            "reason": "Net revenue after 50% channel split.",
            "owner": "revops@acme.test",
        },
    ]
    rulebook = {
        "version": 4,
        "profile": {"currency_code": "USD", "fiscal_year_start_month": 2, "default_pipeline_id": "default"},
        "shared_rules": shared_rules,
    }
    reader = _ForecastM2StubReader(
        deals=deals,
        history=history,
        profile_overrides={"rulebook_version": 4, "shared_rules": shared_rules},
        rulebook=rulebook,
    )

    # Case A: Both Rulebook shared rules inherited -> applied EXACTLY ONCE
    res = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0},
        rulebook=rulebook,
    )
    assert observed_flags, "Expected project_engine_deals to be invoked"
    assert all(flag is False for flag in observed_flags), (
        f"Every sales_forecast call site must pass apply_shared_rules=False; got {observed_flags}"
    )

    preds = _ml_preds_by_id(res)
    # d_partner started at $100K; 0.5x must produce $50K (NOT $25K from double application!)
    assert preds["d_partner"]["amount"] == 50_000.0
    amt_trace = [e for e in preds["d_partner"]["calculation_trace"] if e["step"] == "amount"]
    assert [e["source"] for e in amt_trace] == ["baseline", "rule"]
    assert amt_trace[0]["before"] == 100_000.0
    assert amt_trace[1]["rule_id"] == "rb_half_partner"
    assert amt_trace[1]["before"] == 100_000.0
    assert amt_trace[1]["after"] == 50_000.0

    # d_renewal excluded cleanly by Step 1 (`scope`) once
    assert "d_renewal" not in preds
    rb_summary = res["diagnostics"]["active_rules_summary"]
    by_id = {r["id"]: r for r in rb_summary["rules"]}
    assert by_id["rb_excl_renewal"]["source"] == "rulebook"
    assert by_id["rb_excl_renewal"]["deals_affected"] == 1
    assert by_id["rb_half_partner"]["source"] == "rulebook"
    assert by_id["rb_half_partner"]["deals_affected"] == 1
    assert res["diagnostics"]["overrides_rulebook"]["overrides_rulebook"] is False

    # Case B: Package disables `rb_excl_renewal` via `disabled_rulebook_rules` -> deal MUST stay in scope!
    observed_flags.clear()
    res_disabled = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0, "disabled_rulebook_rules": ["rb_excl_renewal"]},
        rulebook=rulebook,
    )
    assert all(flag is False for flag in observed_flags)
    preds_disabled = _ml_preds_by_id(res_disabled)
    assert "d_renewal" in preds_disabled
    assert preds_disabled["d_partner"]["amount"] == 50_000.0
    orb = res_disabled["diagnostics"]["overrides_rulebook"]
    assert orb["overrides_rulebook"] is True
    assert "rb_excl_renewal" in orb["overridden_rule_ids"]

    # Case C: Package disables `rb_half_partner` via M3 `rulebook_overrides.disabled_rules` -> stays $100K!
    res_rb_ovr = compute_sales_forecast(
        reader,
        as_of="2026-11-18",
        params={"period": "FY27 Q4"},
        config={"backtest_quarters": 0, "rulebook_overrides": {"disabled_rules": ["rb_half_partner"]}},
        rulebook=rulebook,
    )
    preds_ovr = _ml_preds_by_id(res_rb_ovr)
    assert preds_ovr["d_partner"]["amount"] == 100_000.0
    assert "rb_half_partner" in res_rb_ovr["diagnostics"]["overrides_rulebook"]["overridden_rule_ids"]
