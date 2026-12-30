"""Comprehensive unit tests for ForkOps 17 M1 runtime (AC-PKG-2, AC-PKG-3, AC-PKG-5)."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from forkops_core.db.sql_query import validate_sql
from forkops_core.mcp import executor
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider, DemoMemoryReader
from forkops_core.packages import (
    BaseEngine,
    CompileError,
    PackageError,
    PackageRegistry,
    RuleValidationError,
    SlotColumnSpec,
    SlotValidationError,
    SqlSlotContract,
    StepContract,
    allow_local_engines,
    apply_patch_ops,
    apply_step_rules,
    classify_package_tier,
    compile_and_verify,
    compute_ev_waterfall,
    config_hooks,
    dir_to_spec,
    dump_rules_yaml,
    engine_helpers,
    evaluate_condition,
    extract_rule_fields,
    extract_spec_slot_bindings,
    get_base_engine,
    is_query_point_in_time_compatible,
    is_rule_review_overdue,
    list_base_engines,
    load_local_l3_engine,
    load_rules_yaml,
    schema,
    spec_to_dir,
    validate_rule,
    validate_rules,
    validate_slot_rows,
    validate_spec,
)
from forkops_core.packages.rules import (
    SALES_ANALYTICS_STEP_CONTRACTS,
    SALES_FORECAST_STEP_CONTRACTS,
)
from forkops_core.packages.schema import create_package_v2, parse_package_v2
from forkops_core.packages.slots import (
    MAX_SLOT_ROWS,
    MAX_SLOT_TIMEOUT_MS,
    SALES_ANALYTICS_SLOT_CONTRACTS,
    SALES_FORECAST_SLOT_CONTRACTS,
    resolve_slot_results_from_datasets,
    slot_results_to_legacy_hook_results,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _base_rule(**overrides) -> dict:
    rule = {
        "id": "partner_boost",
        "label": "Partner win-prob boost",
        "step": "win_probability",
        "enabled": True,
        "when": {"field": "hs_analytics_source", "op": "eq", "value": "PARTNER"},
        "adjust": {"multiply": 1.5},
        "reason": "Partner-sourced deals convert 1.5x faster in Q4.",
        "owner": "RevOps@Company.com",
        "review_by": "2027-03-31",
    }
    rule.update(overrides)
    return rule


# ── AC-PKG-3: Bounded Declarative YAML Rules Evaluator & Anti-Bloat Guard ─────


def test_ac_pkg_3_rule_schema_operators_and_depth_bounds():
    # All 11 fixed operators evaluate cleanly in pure Decimal
    rec = {
        "amount": Decimal("125000.00"),
        "hs_analytics_source": "PARTNER",
        "segment": "Enterprise",
        "dealname": "Initech Enterprise Expansion ($10-25K tier)",
        "meddpicc_champion": None,
        "owner_email": "maya@co.test",
        "closedate": "2026-12-15",
        "companies": {"industry": "BIOTECHNOLOGY"},
    }
    assert evaluate_condition({"field": "amount", "op": "eq", "value": 125000}, rec) is True
    assert evaluate_condition({"field": "amount", "op": "neq", "value": 100000}, rec) is True
    assert evaluate_condition({"field": "segment", "op": "in", "value": ["enterprise", "strategic"]}, rec) is True
    assert evaluate_condition({"field": "segment", "op": "not_in", "value": ["smb", "self-serve"]}, rec) is True
    assert evaluate_condition({"field": "amount", "op": "gt", "value": 100000}, rec) is True
    assert evaluate_condition({"field": "amount", "op": "gte", "value": 125000}, rec) is True
    assert evaluate_condition({"field": "amount", "op": "lt", "value": 200000}, rec) is True
    assert evaluate_condition({"field": "amount", "op": "lte", "value": 125000}, rec) is True
    assert evaluate_condition({"field": "closedate", "op": "gte", "value": "2026-12-01"}, rec) is True
    assert evaluate_condition({"field": "meddpicc_champion", "op": "is_null"}, rec) is True
    assert evaluate_condition({"field": "owner_email", "op": "not_null"}, rec) is True
    assert evaluate_condition({"field": "dealname", "op": "contains", "value": "$10-25K"}, rec) is True
    assert evaluate_condition({"field": "companies.industry", "op": "eq", "value": "biotechnology"}, rec) is True

    # Depth 2 combinator (`all` -> `any` -> leaves) is VALID
    depth2 = _base_rule(
        when={
            "all": [
                {"field": "segment", "op": "eq", "value": "Enterprise"},
                {
                    "any": [
                        {"field": "meddpicc_champion", "op": "is_null"},
                        {"field": "amount", "op": "gte", "value": 100000},
                    ]
                },
            ]
        }
    )
    canon = validate_rule(depth2, step_contracts=SALES_FORECAST_STEP_CONTRACTS)
    assert canon["owner"] == "revops@company.com"
    assert evaluate_condition(canon["when"], rec) is True
    assert extract_rule_fields(canon) == frozenset({"segment", "meddpicc_champion", "amount"})

    # Depth 3 combinator (`all` -> `any` -> `all`) is REJECTED pointing to `slots:`
    depth3 = _base_rule(
        when={
            "all": [
                {
                    "any": [
                        {
                            "all": [
                                {"field": "amount", "op": "gt", "value": 1000},
                            ]
                        }
                    ]
                }
            ]
        }
    )
    with pytest.raises(RuleValidationError, match=r"depth.*2.*slots:"):
        validate_rule(depth3, step_contracts=SALES_FORECAST_STEP_CONTRACTS)


@pytest.mark.parametrize(
    "bad_rule",
    [
        # Disallowed operator
        _base_rule(when={"field": "dealname", "op": "regex", "value": "^Ent"}),
        _base_rule(when={"field": "dealname", "op": "like", "value": "%Ent%"}),
        # Loops
        _base_rule(for_loop={"x": [1, 2]}),
        {**_base_rule(), "for": "deal in deals"},
        _base_rule(when={"while": [{"field": "amount", "op": "gt", "value": 0}]}),
        _base_rule(when={"map": [{"field": "amount", "op": "gt", "value": 0}]}),
        # Variables
        {**_base_rule(), "vars": {"x": 1.5}},
        _base_rule(when={"let": {"x": 1}}),
        _base_rule(when={"field": "amount", "op": "eq", "value": "$quota"}),
        # Cross-row aggregations
        {**_base_rule(), "aggregate": "sum(amount)"},
        _base_rule(when={"field": "SUM(amount)", "op": "gt", "value": 100}),
        _base_rule(when={"group_by": "owner_email"}),
        # Inter-field arithmetic & formulas
        _base_rule(when={"field": "amount * 2", "op": "gt", "value": 100}),
        _base_rule(when={"field": "amount", "op": "gt", "value": "quota * 0.5"}),
        _base_rule(when={"field": "amount", "op": "gt", "value": {"field": "quota"}}),
        _base_rule(when={"field": "dealname", "op": "eq", "value": "=amount * 2"}),
        _base_rule(adjust={"multiply": "amount / 1000"}),
        # Subqueries & scripting
        _base_rule(when={"field": "dealname", "op": "eq", "value": "SELECT hubspot_id FROM forkops_query.v_deals"}),
        {**_base_rule(), "script": "return amount * 2"},
        _base_rule(when={"field": "dealname", "op": "eq", "value": "{{ amount * 2 }}"}),
    ],
)
def test_ac_pkg_3_anti_bloat_guard_enforced_in_gate1(bad_rule: dict):
    spec = {
        "schema_version": 2,
        "title": "Forecast With Bloat Rule",
        "summary": "Must be blocked in Gate 1.",
        "extends": "sales_forecast@v1",
        "rules": [bad_rule],
    }
    report = compile_and_verify(spec, reader=None)
    assert report.ok is False
    assert any(d.gate == 1 for d in report.diagnostics)
    # Every anti-bloat rejection (except plain unknown field) points to slots:
    if "for_loop" not in bad_rule:
        assert any("slots:" in d.message for d in report.diagnostics), report.diagnostics


def test_ac_pkg_3_required_metadata_step_actions_and_advisory_review_by():
    for req_key in ("id", "label", "step", "when", "adjust", "reason", "owner"):
        incomplete = _base_rule()
        del incomplete[req_key]
        with pytest.raises(RuleValidationError, match="missing required field"):
            validate_rule(incomplete)

    # Bad email, bad slug, bad date, duplicate ID
    with pytest.raises(RuleValidationError, match="email"):
        validate_rule(_base_rule(owner="not-an-email"))
    with pytest.raises(RuleValidationError, match="lowercase slug"):
        validate_rule(_base_rule(id="BadSlug"))
    with pytest.raises(RuleValidationError, match="review_by"):
        validate_rule(_base_rule(review_by="not-a-date"))
    with pytest.raises(RuleValidationError, match="Duplicate rule id"):
        validate_rules([_base_rule(id="dup_1"), _base_rule(id="dup_1")])

    # Action validated strictly against step contract
    with pytest.raises(RuleValidationError, match="not allowed for step 'scope'"):
        validate_rule(
            _base_rule(step="scope", adjust={"multiply": 1.2}),
            step_contracts=SALES_FORECAST_STEP_CONTRACTS,
        )
    with pytest.raises(RuleValidationError, match="does not accept YAML rule actions"):
        validate_rule(
            _base_rule(step="pacing_curve", adjust={"set": 10}),
            step_contracts=SALES_ANALYTICS_STEP_CONTRACTS,
        )

    # Past-due `review_by` is ADVISORY ONLY — never disables the rule!
    past_due = validate_rule(_base_rule(review_by="2020-01-01"), step_contracts=SALES_FORECAST_STEP_CONTRACTS)
    assert is_rule_review_overdue(past_due, as_of=date(2026, 11, 18)) is True
    res = apply_step_rules(
        "win_probability",
        {"hs_analytics_source": "PARTNER"},
        Decimal("0.40"),
        [past_due],
        clamp_bounds=(Decimal("0.02"), Decimal("0.95")),
    )
    assert res.changed is True
    assert res.final_value == Decimal("0.600")
    assert res.matched_rule_ids == ("partner_boost",)

    # Quoted negative numeric literals (e.g. "-0.15", "-5.5") parse cleanly while arithmetic stays rejected
    neg_add = validate_rule(
        _base_rule(id="neg_prob_nudge", step="win_probability", adjust={"add": "-0.15"}),
        step_contracts=SALES_FORECAST_STEP_CONTRACTS,
    )
    assert neg_add["adjust"] == {"add": -0.15}
    neg_bias = validate_rule(
        _base_rule(id="neg_rollup_bias", step="rollup", adjust={"bias_adjust": "-5.5"}),
        step_contracts=SALES_FORECAST_STEP_CONTRACTS,
    )
    assert neg_bias["adjust"] == {"bias_adjust": -5.5}
    with pytest.raises(RuleValidationError, match="slots:"):
        validate_rule(
            _base_rule(id="bad_sub", step="amount", adjust={"set": "amount - 10"}),
            step_contracts=SALES_FORECAST_STEP_CONTRACTS,
        )

    # Explicitly disabled rule does NOT fire
    disabled = validate_rule(_base_rule(enabled=False), step_contracts=SALES_FORECAST_STEP_CONTRACTS)
    res_off = apply_step_rules("win_probability", {"hs_analytics_source": "PARTNER"}, Decimal("0.40"), [disabled])
    assert res_off.changed is False
    assert res_off.traces == ()


def test_ac_pkg_3_pure_decimal_evaluation_stacking_traces_and_ev_waterfall():
    rules = validate_rules(
        [
            _base_rule(
                id="whale_cap",
                label="Cap mega-deals at $500K",
                step="amount",
                when={"field": "amount", "op": "gt", "value": 500000},
                adjust={"cap": 500000},
            ),
            _base_rule(
                id="partner_boost",
                label="Partner 1.5x lift",
                step="win_probability",
                when={"field": "hs_analytics_source", "op": "eq", "value": "PARTNER"},
                adjust={"multiply": 1.5},
            ),
            _base_rule(
                id="commit_gate",
                label="Downgrade Commit missing champion",
                step="forecast_category",
                when={
                    "all": [
                        {"field": "forecast_category", "op": "eq", "value": "commit"},
                        {"field": "meddpicc_champion", "op": "is_null"},
                    ]
                },
                adjust={"downgrade_to": "best_case"},
            ),
            _base_rule(
                id="stale_flag",
                label="Flag missing champion",
                step="risk_flags",
                when={"field": "meddpicc_champion", "op": "is_null"},
                adjust={"flag": {"severity": "high", "category": "de_risk", "message": "Missing champion"}},
            ),
        ],
        step_contracts=SALES_FORECAST_STEP_CONTRACTS,
    )

    # SQL slot + YAML stacking + 95% clamp
    stacked = apply_step_rules(
        "win_probability",
        {"hs_analytics_source": "PARTNER"},
        Decimal("0.40"),
        rules,
        sql_slot_value=Decimal("0.70"),
        sql_slot_label="Custom SQL win model",
        clamp_bounds=(Decimal("0.02"), Decimal("0.95")),
    )
    assert stacked.final_value == Decimal("0.95")  # 0.70 * 1.5 = 1.05 -> clamped to 0.95
    assert [t["source"] for t in stacked.traces] == ["baseline", "sql_slot", "rule"]
    assert stacked.traces[2]["rule_id"] == "partner_boost"

    # Untouched deal produces EMPTY trace
    untouched = apply_step_rules(
        "win_probability",
        {"hs_analytics_source": "INBOUND"},
        Decimal("0.40"),
        rules,
        clamp_bounds=(Decimal("0.02"), Decimal("0.95")),
    )
    assert untouched.changed is False
    assert untouched.traces == ()

    # `downgrade_to` never upgrades a lower category
    omitted_res = apply_step_rules(
        "forecast_category",
        {"forecast_category": "omitted", "meddpicc_champion": None},
        "omitted",
        [
            validate_rule(
                _base_rule(
                    id="never_upgrade",
                    step="forecast_category",
                    when={"field": "meddpicc_champion", "op": "is_null"},
                    adjust={"downgrade_to": "best_case"},
                ),
                step_contracts=SALES_FORECAST_STEP_CONTRACTS,
            )
        ],
    )
    assert omitted_res.final_value == "omitted"
    assert omitted_res.changed is False

    # Sequential EV waterfall attribution conserves EV to $0.00 in pure Decimal!
    deals = [
        {
            "hubspot_id": "d1",
            "amount": Decimal("800000"),
            "win_probability": Decimal("0.50"),
            "hs_analytics_source": "PARTNER",
            "forecast_category": "commit",
            "meddpicc_champion": None,
        },
        {
            "hubspot_id": "d2",
            "amount": Decimal("100000"),
            "win_probability": Decimal("0.30"),
            "hs_analytics_source": "INBOUND",
            "forecast_category": "pipeline",
            "meddpicc_champion": "VP Eng",
        },
    ]
    wf = compute_ev_waterfall(deals, rules, as_of="2026-11-18")
    # Baseline EV: 800k*0.50 + 100k*0.30 = 400k + 30k = 430k
    # After whale_cap: 500k*0.50 + 30k = 280k (delta = -150k)
    # After partner_boost: 500k*0.75 + 30k = 405k (delta = +125k)
    # commit_gate & stale_flag: delta EV = 0
    assert wf["baseline_expected_amount"] == Decimal("430000")
    assert wf["final_expected_amount"] == Decimal("405000")
    assert wf["total_delta_expected_amount"] == Decimal("-25000")
    assert sum((i["delta_expected_amount"] for i in wf["rule_impacts"]), Decimal(0)) == wf["total_delta_expected_amount"]
    by_id = {i["rule_id"]: i for i in wf["rule_impacts"]}
    assert by_id["whale_cap"]["delta_expected_amount"] == Decimal("-150000")
    assert by_id["partner_boost"]["delta_expected_amount"] == Decimal("125000")
    assert by_id["commit_gate"]["category_shifts"] == {"commit->best_case": 1}
    assert by_id["commit_gate"]["category_shift_dollars"] == Decimal("500000")
    assert by_id["stale_flag"]["flags_raised"] == 1
    assert by_id["stale_flag"]["delta_expected_amount"] == Decimal("0")
    assert wf["deal_states"]["d2"]["traces"] == []


def test_rules_yaml_and_slots_lossless_git_db_roundtrip_and_patch_ops(tmp_path: Path):
    spec = validate_spec({
        "schema_version": 2,
        "title": "Custom Forecast With Rules & Slots",
        "summary": "Tests lossless Git <-> DB roundtrip of rules.yaml and slots.",
        "extends": "sales_forecast@v1",
        "queries": {
            "my_scope": {"sql": "SELECT hubspot_id FROM forkops_query.v_deals WHERE is_open"},
        },
        "slots": {"scope": "my_scope"},
        "rules": [_base_rule()],
    })
    assert classify_package_tier(spec) == "L2"

    # Pure rules-only fork without SQL slots/queries stays Tier L1!
    l1_rules_spec = validate_spec({
        "schema_version": 2,
        "title": "Rules Only L1 Forecast",
        "summary": "Pure YAML rules only.",
        "extends": "sales_forecast@v1",
        "rules": [_base_rule()],
    })
    assert classify_package_tier(l1_rules_spec) == "L1"

    # Git dir roundtrip writes rules.yaml + slots in forkops.yaml and preserves identical SHA-256
    pkg_dir = tmp_path / "custom_fc"
    spec_to_dir(spec, name="custom_fc", version="v1", out_dir=pkg_dir)
    assert (pkg_dir / "rules.yaml").is_file()
    reloaded = dir_to_spec(pkg_dir)
    assert reloaded.spec == spec

    pkg_dir_2 = tmp_path / "custom_fc_2"
    spec_to_dir(reloaded.spec, name="custom_fc", version="v1", out_dir=pkg_dir_2)
    reloaded_2 = dir_to_spec(pkg_dir_2)
    assert reloaded_2.compiled_spec_sha256 == reloaded.compiled_spec_sha256

    # PackageV2 create <-> parse canonical roundtrip
    pv2 = create_package_v2("custom_fc", "v1", spec, note="with rules & slots")
    parsed = parse_package_v2(pv2.definition_yaml, pv2.context_yaml)
    assert parsed.rules == spec["rules"]
    assert parsed.slots == spec["slots"]

    # Patch ops: upsert_rule / remove_rule / set_slots
    patched = apply_patch_ops(
        spec,
        [
            {"op": "upsert_rule", "rule": _base_rule(id="whale_cap", step="amount", adjust={"cap": 250000})},
            {"op": "remove_rule", "id": "partner_boost"},
            {"op": "set_slots", "slots": None},
        ],
    )
    assert [r["id"] for r in patched["rules"]] == ["whale_cap"]
    assert "slots" not in patched

    # Duplicate keys in rules.yaml fail closed
    with pytest.raises(CompileError, match="duplicate key"):
        load_rules_yaml("rules:\n  - id: a\n    id: b\n")
    # Dumping and reloading rules.yaml directly is lossless
    dumped = dump_rules_yaml(spec["rules"])
    assert load_rules_yaml(dumped, step_contracts=SALES_FORECAST_STEP_CONTRACTS) == spec["rules"]


# ── AC-PKG-2: Generic SQL Slots & Legacy config_hooks Shim Parity ─────────────


def test_ac_pkg_2_slot_contracts_bounds_and_pit_ast_detection():
    # Core limits enforced on SqlSlotContract
    with pytest.raises(ValueError, match="max_rows"):
        SqlSlotContract(
            slot_name="bad_rows",
            required_columns=(SlotColumnSpec("hubspot_id", "text"),),
            max_rows=MAX_SLOT_ROWS + 1,
        )
    with pytest.raises(ValueError, match="timeout_ms"):
        SqlSlotContract(
            slot_name="bad_timeout",
            required_columns=(SlotColumnSpec("hubspot_id", "text"),),
            timeout_ms=MAX_SLOT_TIMEOUT_MS + 1,
        )

    # All declared contracts exist on official engines
    assert set(SALES_ANALYTICS_SLOT_CONTRACTS.keys()) == {"deal_scope", "pacing_curve", "stage_weights"}
    assert set(SALES_FORECAST_SLOT_CONTRACTS.keys()) == {
        "scope",
        "amount",
        "forecast_category",
        "rollup",
        "win_probability",
        "create_and_close",
        "risk_flags",
    }

    # Strict bounds validation
    wp_contract = SALES_FORECAST_SLOT_CONTRACTS["win_probability"]
    norm, _ = validate_slot_rows(
        wp_contract,
        [{"hubspot_id": "101", "win_probability": 0.65, "reason": "Strong champion"}],
        query_ref="wp_q",
    )
    assert norm[0]["win_probability"] == Decimal("0.65")
    with pytest.raises(SlotValidationError, match="must be <= 1"):
        validate_slot_rows(wp_contract, [{"hubspot_id": "101", "win_probability": 1.25}], query_ref="wp_q")

    # fail_closed vs default_for_missing_rows on 0 rows
    strict_c = SqlSlotContract(
        slot_name="strict_scope",
        required_columns=(SlotColumnSpec("hubspot_id", "text"),),
        fallback_behavior="fail_closed",
    )
    with pytest.raises(SlotValidationError, match="fail_closed"):
        validate_slot_rows(strict_c, [], query_ref="empty_q")
    assert validate_slot_rows(wp_contract, [], query_ref="empty_q") == ([], 0)

    # Point-in-time AST check
    live_q = validate_sql("SELECT hubspot_id, 0.5 AS win_probability FROM forkops_query.v_deals WHERE is_open")
    pit_q = validate_sql("SELECT hubspot_id, 0.5 AS win_probability FROM forkops_query.v_deal_timeline WHERE is_open")
    assert is_query_point_in_time_compatible(live_q) is False
    assert is_query_point_in_time_compatible(pit_q) is True


def test_ac_pkg_2_legacy_config_hooks_shim_exact_parity_with_slots():
    # Sales Analytics: legacy hooks vs explicit `slots:` produce IDENTICAL resolved hooks & config overrides
    datasets = {
        "ent_deals": {
            "columns": [{"name": "hubspot_id", "type": "text"}],
            "rows": [{"hubspot_id": "101"}, {"hubspot_id": "102"}],
        },
        "custom_curve": {
            "columns": [{"name": "month_index", "type": "integer"}, {"name": "weight", "type": "numeric"}],
            "rows": [
                {"month_index": 1, "weight": 20},
                {"month_index": 2, "weight": 30},
                {"month_index": 3, "weight": 50},
            ],
        },
        "custom_weights": {
            "columns": [
                {"name": "stage_id", "type": "text"},
                {"name": "stage_label", "type": "text"},
                {"name": "weight", "type": "numeric"},
            ],
            "rows": [{"stage_id": "neg", "stage_label": "Negotiation", "weight": 75}],
        },
    }
    legacy_spec = {
        "extends": "sales_analytics@v1",
        "config": {
            "scope": {"deal_filter_query": "ent_deals"},
            "pacing": {"curve": {"type": "sql_query", "query_ref": "custom_curve"}},
            "coverage": {"stage_weights_query": "custom_weights"},
        },
    }
    slots_spec = {
        "extends": "sales_analytics@v1",
        "slots": {
            "deal_scope": "ent_deals",
            "pacing_curve": "custom_curve",
            "stage_weights": "custom_weights",
        },
    }

    legacy_bindings = extract_spec_slot_bindings(legacy_spec, extends="sales_analytics@v1")
    slot_bindings = extract_spec_slot_bindings(slots_spec, extends="sales_analytics@v1")
    assert all(b.is_legacy_shim for b in legacy_bindings)
    assert all(not b.is_legacy_shim for b in slot_bindings)

    legacy_sr = resolve_slot_results_from_datasets(
        bindings=legacy_bindings,
        slot_contracts=SALES_ANALYTICS_SLOT_CONTRACTS,
        sql_datasets=datasets,
    )
    slots_queries = {
        "ent_deals": {"sql": "SELECT hubspot_id FROM forkops_query.v_deal_timeline WHERE is_open"},
        "custom_curve": {"sql": "SELECT 1 AS month_index, 20::numeric AS weight"},
        "custom_weights": {"sql": "SELECT stage_id, stage_label, 75::numeric AS weight FROM forkops_query.v_pipeline_stages"},
    }
    slots_sr = resolve_slot_results_from_datasets(
        bindings=slot_bindings,
        slot_contracts=SALES_ANALYTICS_SLOT_CONTRACTS,
        sql_datasets=datasets,
        queries=slots_queries,
    )
    assert slots_sr["deal_scope"].sql == slots_queries["ent_deals"]["sql"]
    assert slots_sr["deal_scope"].point_in_time_compatible is True
    legacy_hooks, legacy_ov = slot_results_to_legacy_hook_results(legacy_sr)
    slots_hooks, slots_ov = slot_results_to_legacy_hook_results(slots_sr)

    assert legacy_hooks["allowed_deal_ids"] == slots_hooks["allowed_deal_ids"] == frozenset({"101", "102"})
    assert legacy_hooks["stage_weights"] == slots_hooks["stage_weights"] == {"neg": 0.75, "Negotiation": 0.75}
    assert legacy_hooks["pacing_curve"] == slots_hooks["pacing_curve"]
    assert legacy_ov == slots_ov

    # Sales Forecast: legacy `deal_filter_query` + `custom_play_queries` (even with hubspot_id+category+severity!)
    sf_datasets = {
        "sf_scope": {"columns": [{"name": "hubspot_id", "type": "text"}], "rows": [{"hubspot_id": "201"}]},
        "stale_plays": {
            "columns": [
                {"name": "play_key", "type": "text"},
                {"name": "headline", "type": "text"},
                {"name": "dollar_impact", "type": "numeric"},
                {"name": "recommended_action", "type": "text"},
                {"name": "category", "type": "text"},
                {"name": "severity", "type": "text"},
                {"name": "hubspot_id", "type": "text"},
            ],
            "rows": [
                {
                    "play_key": "stale_ent",
                    "headline": "Enterprise deal stalled 30d",
                    "dollar_impact": 150000,
                    "recommended_action": "Schedule executive sponsor call",
                    "category": "de_risk",
                    "severity": "high",
                    "hubspot_id": "201",
                }
            ],
        },
    }
    sf_legacy_spec = {
        "extends": "sales_forecast@v1",
        "config": {"deal_filter_query": "sf_scope", "custom_play_queries": ["stale_plays"]},
    }
    sf_bindings = extract_spec_slot_bindings(sf_legacy_spec, extends="sales_forecast@v1")
    assert {b.slot_name for b in sf_bindings} == {"scope", "risk_flags"}
    sf_sr = resolve_slot_results_from_datasets(
        bindings=sf_bindings,
        slot_contracts=SALES_FORECAST_SLOT_CONTRACTS,
        sql_datasets=sf_datasets,
    )
    sf_hooks, _ = slot_results_to_legacy_hook_results(sf_sr)
    assert sf_hooks["allowed_deal_ids"] == frozenset({"201"})
    assert len(sf_hooks["custom_play_rows"]) == 1
    assert sf_hooks["custom_play_rows"][0][1][0]["play_key"] == "stale_ent"

    # Existing config_hooks direct helper functions keep 100% parity
    assert config_hooks.parse_sql_deal_filter_rows([{"deal_hubspot_id": "99"}], query_ref="q") == frozenset({"99"})


# ── AC-PKG-5: Dynamic Engine Registry, Entry Points, L3 Loader & Decoupling ───


def test_ac_pkg_5_no_allowed_extends_and_both_official_engines_uniform():
    assert not hasattr(schema, "ALLOWED_EXTENDS")
    engines = list_base_engines()
    names = {e.name for e in engines}
    assert {"sales_analytics", "sales_forecast"} <= names

    sa = get_base_engine("sales_analytics@v1")
    sf = get_base_engine("sales_forecast@v1")
    assert sa is not None and sf is not None
    assert set(sa.slot_contracts.keys()) == {"deal_scope", "pacing_curve", "stage_weights"}
    assert set(sa.steps.keys()) == {"scope", "amount", "pacing_curve", "stage_weights"}
    assert set(sf.slot_contracts.keys()) == {
        "scope", "amount", "forecast_category", "rollup",
        "win_probability", "create_and_close", "risk_flags",
    }
    assert set(sf.steps.keys()) == {
        "scope", "amount", "forecast_category", "rollup",
        "win_probability", "create_and_close", "risk_flags",
    }


def test_ac_pkg_5_entry_point_discovery_and_dynamic_extends():
    custom_engine = BaseEngine(
        name="renewal_radar",
        version="v1",
        title="Renewal Radar",
        summary="Custom renewal forecasting plugin via entry points.",
        when_to_use="Track upcoming renewals.",
        execution_mode="sync",
        config_schema={"type": "object", "properties": {}},
        default_config={},
        outputs_schema=[{"id": "renewal_summary", "columns": ["metric", "value"]}],
        default_scenarios=[],
        default_views=[],
        default_workflows=[],
        context={},
        compute_fn=lambda reader, **kw: {
            "headline": "Renewal Radar ready",
            "outputs": [{"id": "renewal_summary", "title": "Summary", "rows": [{"metric": "arr", "value": 100}]}],
        },
        steps={
            "retention": StepContract(
                name="retention",
                allowed_actions=frozenset({"multiply", "set"}),
                value_type="decimal",
            )
        },
        slot_contracts={
            "account_scope": SqlSlotContract(
                slot_name="account_scope",
                required_columns=(SlotColumnSpec("hubspot_id", "text"),),
            )
        },
    )

    # Isolated registry tests entry-point discovery cleanly
    reg = PackageRegistry()
    fake_ep = SimpleNamespace(name="renewal_radar", load=lambda: (lambda: custom_engine))
    discovered = reg.discover_entry_points(entry_points=[fake_ep])
    assert len(discovered) == 1
    assert discovered[0].source == "entry_point"
    assert reg.get("renewal_radar@v1") is not None

    # Register temporarily on default_registry and verify validate_spec accepts extends without ALLOWED_EXTENDS
    from forkops_core.packages.registry import default_registry

    try:
        default_registry.register(discovered[0])
        fork_spec = validate_spec({
            "schema_version": 2,
            "title": "My Renewal Radar",
            "summary": "Extends dynamic entry-point engine.",
            "extends": "renewal_radar@v1",
            "queries": {"my_accts": {"sql": "SELECT hubspot_id FROM forkops_query.v_deals LIMIT 10"}},
            "slots": {"account_scope": "my_accts"},
            "rules": [
                _base_rule(id="ret_lift", step="retention", adjust={"multiply": 1.05}),
            ],
        })
        assert fork_spec["extends"] == "renewal_radar@v1"

        # Disallowed slot on dynamic engine fails Gate 1
        with pytest.raises(SlotValidationError, match="not a declared SQL slot"):
            validate_spec({
                "schema_version": 2,
                "title": "Bad Slot",
                "summary": "Unknown slot.",
                "extends": "renewal_radar@v1",
                "queries": {"q1": {"sql": "SELECT hubspot_id FROM forkops_query.v_deals LIMIT 1"}},
                "slots": {"nonexistent_slot": "q1"},
            })
    finally:
        default_registry._engines.pop("renewal_radar", None)


def test_ac_pkg_5_self_hosted_l3_loader_on_off_and_cloud_fail_closed(tmp_path: Path, monkeypatch):
    # Create a real Tier L3 local package with engine/__init__.py + engine/helpers.py + engine/compute.py
    pkg_dir = tmp_path / "custom_l3_scorer"
    (pkg_dir / "engine").mkdir(parents=True)
    (pkg_dir / "forkops.yaml").write_text(
        "schema_version: 2\n"
        "name: custom_l3_scorer\n"
        "version: v1\n"
        "title: Custom L3 Scorer\n"
        "summary: Self-hosted custom Python compute engine.\n",
        encoding="utf-8",
    )
    (pkg_dir / "views").mkdir()
    (pkg_dir / "views" / "overview.yaml").write_text(
        "id: overview\n"
        "title: Overview\n"
        "mode: blocks\n"
        "blocks:\n"
        "  - id: note\n"
        "    kind: callout\n"
        "    span: 12\n"
        "    template: Ready\n",
        encoding="utf-8",
    )
    (pkg_dir / "engine" / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "engine" / "helpers.py").write_text(
        "from decimal import Decimal\n"
        "def scale(v):\n"
        "    return Decimal(str(v)) * Decimal('2')\n",
        encoding="utf-8",
    )
    (pkg_dir / "engine" / "compute.py").write_text(
        "from .helpers import scale\n"
        "def compute(reader, config=None, params=None, rules=None, slot_results=None):\n"
        "    return {\n"
        "        'headline': f'L3 score={scale(21)}',\n"
        "        'outputs': [{'id': 'score', 'title': 'Score', 'rows': [{'metric': 'score', 'value': int(scale(21))}]}],\n"
        "    }\n",
        encoding="utf-8",
    )

    # 1. Default off -> fails closed!
    assert allow_local_engines(env={}) is False
    with pytest.raises(CompileError, match="FORKOPS_ALLOW_LOCAL_ENGINES=1"):
        load_local_l3_engine(pkg_dir, env={})

    # 2. Cloud mode -> ALWAYS fails closed, even when FORKOPS_ALLOW_LOCAL_ENGINES=1!
    for cloud_env in (
        {"FORKOPS_ALLOW_LOCAL_ENGINES": "1", "FORKOPS_CLOUD_MODE": "1"},
        {"FORKOPS_ALLOW_LOCAL_ENGINES": "1", "FORKOPS_DEPLOYMENT_MODE": "cloud"},
        {"FORKOPS_ALLOW_LOCAL_ENGINES": "1", "FORKOPS_HOSTED": "true"},
    ):
        assert allow_local_engines(env=cloud_env) is False
        with pytest.raises(CompileError, match="disabled in Cloud mode"):
            load_local_l3_engine(pkg_dir, env=cloud_env)

    # 3. Self-hosted with FORKOPS_ALLOW_LOCAL_ENGINES=1 -> loads & executes cleanly via executor!
    assert allow_local_engines(env={"FORKOPS_ALLOW_LOCAL_ENGINES": "1"}) is True
    eng = load_local_l3_engine(pkg_dir, env={"FORKOPS_ALLOW_LOCAL_ENGINES": "1"})
    assert eng.name == "custom_l3_scorer"
    assert eng.source == "local_l3"

    from forkops_core.packages.registry import default_registry

    monkeypatch.setenv("FORKOPS_ALLOW_LOCAL_ENGINES", "1")
    monkeypatch.delenv("FORKOPS_CLOUD_MODE", raising=False)
    try:
        default_registry.register(eng)
        actor = DemoMemoryAuthProvider().resolve_actor()
        reader = DemoMemoryReader(actor)
        res = executor.execute_package(reader, package="custom_l3_scorer", include_ui=False)
        sc = res["structured_content"]
        assert sc["headline"] == "L3 score=42"
        assert sc["outputs"][0]["rows"][0]["value"] == 42

        # Flipping into Cloud mode fails closed even if already registered!
        monkeypatch.setenv("FORKOPS_CLOUD_MODE", "1")
        with pytest.raises(PackageError, match="Local Tier L3 engine"):
            executor.execute_package(reader, package="custom_l3_scorer", include_ui=False)
    finally:
        default_registry._engines.pop("custom_l3_scorer", None)


def test_ac_pkg_5_zero_cross_package_import_in_ml_and_formatter_parity():
    ml_path = REPO_ROOT / "packages" / "sales_forecast" / "engine" / "ml.py"
    tree = ast.parse(ml_path.read_text(encoding="utf-8"), filename=str(ml_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert "sales_analytics" not in mod, f"Found forbidden cross-package import: {mod}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "sales_analytics" not in alias.name

    from packages.sales_analytics.engine import formatters as sa_fmt

    assert engine_helpers.currency_symbol("EUR") == sa_fmt.currency_symbol("EUR") == "€"
    assert engine_helpers.money(Decimal("1250000")) == sa_fmt.money(Decimal("1250000")) == "$1.25M"
    assert engine_helpers.signed_money(Decimal("-42000")) == sa_fmt.signed_money(Decimal("-42000"))
    assert engine_helpers.pct(Decimal("49.295")) == sa_fmt.pct(Decimal("49.295")) == "49.3%"
    assert engine_helpers.pts(Decimal("5.2")) == sa_fmt.pts(Decimal("5.2")) == "+5.2 pts"
    assert engine_helpers.multiple(Decimal("3.0")) == sa_fmt.multiple(Decimal("3.0")) == "3.0x"
    assert engine_helpers.days_text(1) == sa_fmt.days_text(1) == "1 day"
    assert engine_helpers.deal_size_label("<$10k") == sa_fmt.deal_size_label("<$10k") == "<$10K"
