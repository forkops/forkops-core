"""Unit tests for ForkOps 17 Milestone 3 (Workspace Rulebook, Run Lineage, Override Forks & Upgrade).

Covers:
  - AC-DEF-1: Rulebook validation, `close_date_field`, `segments`, `shared_rules`,
    cross-package inheritance parity (`sales_analytics` + `sales_forecast`),
    `overrides_rulebook` provenance, and deterministic `applied_rules_digest`.
  - AC-DEF-2: Sparse ID-keyed overrides computation + lossless round-trip,
    ID-keyed 3-way merge in `upgrade.py` (clean independent merges + explicit
    conflicts when upstream modifies an overridden ID), and CLI Git pull/push
    round-trip of `overrides.yaml` & `rules.yaml`.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from packages.sales_analytics.engine.pulse_adapter import run_revenue_pulse

from forkops_core.cli.main import main as cli_main
from forkops_core.mcp.demo_memory import DemoMemoryAuthProvider
from forkops_core.mcp.semantic_service import (
    get_rulebook_version,
    get_workspace_profile,
    list_rulebook_versions,
)
from forkops_core.packages.compiler import dir_to_spec, spec_to_dir
from forkops_core.packages.engine_helpers import (
    load_engine_rulebook,
    project_engine_deals_with_provenance,
)
from forkops_core.packages.overrides import (
    apply_spec_overrides,
    build_run_lineage,
    compute_applied_rules_digest,
    compute_spec_overrides,
    dump_overrides_yaml,
    dump_rules_yaml,
    load_overrides_yaml,
    load_rules_yaml,
)
from forkops_core.packages.semantic_profile import (
    extract_deal_close_date,
    resolve_rulebook_inheritance,
    validate_close_date_field,
    validate_rulebook_payload,
    validate_shared_rules,
)
from forkops_core.packages.upgrade import preview_upgrade


def _sample_rule(
    rid: str = "exclude_test_deals",
    *,
    step: str = "scope",
    field: str = "dealname",
    op: str = "contains",
    value: object = "[Test]",
    adjust: dict | None = None,
    enabled: bool = True,
    review_by: str | None = None,
) -> dict:
    rule = {
        "id": rid,
        "label": f"Rule {rid}",
        "step": step,
        "enabled": enabled,
        "when": {"field": field, "op": op, "value": value},
        "adjust": adjust or ({"exclude": True} if step == "scope" else {"multiply": 0.5}),
        "reason": "Company-wide revenue recognition policy",
        "owner": "revops@acme.test",
    }
    if review_by is not None:
        rule["review_by"] = review_by
    return rule


# ── 1. Workspace Rulebook Validation & Schema Guards (FR-DEF-601) ────────────


def test_rulebook_validation_accepts_valid_profile_and_shared_rules():
    profile, shared_rules = validate_rulebook_payload(
        {
            "fiscal_year_start_month": 2,
            "revenue_field": "custom_fields.net_new_arr",
            "close_date_field": "custom_fields.recognition_date",
            "currency_code": "usd",
            "default_pipeline_id": "pipe_main",
            "excluded_deal_types": ["Renewal", "renewal"],
            "excluded_stage_ids": ["dq_stage"],
            "excluded_owner_emails": ["Bot@Acme.Test"],
            "dimension_mappings": {"segment": {"source": "deals.custom_fields.icp_tier", "label": "ICP Tier"}},
            "segments": {
                "enterprise": {"label": "Enterprise", "min_amount": 100000},
                "mid_market": {"label": "Mid-Market", "min_amount": 25000, "max_amount": 99999},
            },
            "status": "confirmed",
        },
        [
            _sample_rule("exclude_sandbox", step="scope", field="dealname", op="contains", value="[Test]"),
            _sample_rule(
                "annualize_multiyear",
                step="amount",
                field="dealtype",
                op="eq",
                value="multi_year",
                adjust={"multiply": 0.5},
                review_by="2027-06-30",
            ),
        ],
    )
    assert profile["revenue_field"] == "custom_fields.net_new_arr"
    assert profile["close_date_field"] == "custom_fields.recognition_date"
    assert profile["currency_code"] == "USD"
    assert profile["excluded_deal_types"] == ["renewal"]
    assert profile["excluded_owner_emails"] == ["bot@acme.test"]
    assert profile["segments"]["enterprise"]["min_amount"] == 100000.0
    assert [r["id"] for r in shared_rules] == ["exclude_sandbox", "annualize_multiyear"]


def test_rulebook_validation_rejects_package_only_steps_bad_operators_and_deep_nesting():
    # Package-specific steps (e.g. win_probability) are forbidden in Workspace Rulebook shared_rules
    with pytest.raises(ValueError, match="scope|amount"):
        validate_shared_rules([
            _sample_rule("bad_step", step="win_probability", adjust={"multiply": 1.2}),
        ])

    # Unknown condition operator rejected
    with pytest.raises(ValueError, match="not allowed|operator"):
        validate_shared_rules([
            _sample_rule("bad_op", step="scope", op="regex_eval", value=".*"),
        ])

    # Nesting depth > 2 rejected
    deep_cond = {"all": [{"any": [{"all": [{"field": "amount", "op": "gt", "value": 100}]}]}]}
    bad_rule = _sample_rule("too_deep", step="scope")
    bad_rule["when"] = deep_cond
    with pytest.raises(ValueError, match="depth"):
        validate_shared_rules([bad_rule])

    # Invalid close_date_field rejected
    with pytest.raises(ValueError, match="close_date_field"):
        validate_close_date_field("DROP TABLE deals")

    # Missing required owner/reason rejected
    no_reason = _sample_rule("missing_reason")
    no_reason["reason"] = ""
    with pytest.raises(ValueError, match="reason"):
        validate_shared_rules([no_reason])


def test_extract_deal_close_date_and_demo_memory_rulebook_compat():
    deal = {
        "closedate": "2026-12-15",
        "custom_fields": {"recognition_date": "2026-12-20"},
    }
    assert extract_deal_close_date(deal, None) == "2026-12-15"
    assert extract_deal_close_date(deal, "closedate") == "2026-12-15"
    assert extract_deal_close_date(deal, "custom_fields.recognition_date") == "2026-12-20"
    assert extract_deal_close_date(deal, "custom_fields.missing_field") is None

    # Zero-Docker DemoMemoryReader exposes versioned rulebook v1 seamlessly
    auth = DemoMemoryAuthProvider()
    actor = auth.resolve_actor()
    with auth.open_reader(actor) as reader:
        prof = get_workspace_profile(reader)
        assert prof["rulebook_version"] == 1
        assert prof["shared_rules"] == []
        versions = list_rulebook_versions(reader)
        assert len(versions) == 1 and versions[0]["version"] == 1
        v1 = get_rulebook_version(reader, version=1)
        assert v1 is not None and v1["rulebook_version"] == 1
        rb = load_engine_rulebook(reader)
        assert rb["rulebook_version"] == 1


# ── 2. Cross-Package Rulebook Inheritance Parity & Provenance (AC-DEF-1) ─────


class _StubRulebookReader:
    def __init__(self, *, deals: list[dict], rulebook_row: dict) -> None:
        self.conn = None
        self.team_id = uuid4()
        self.actor_role = "owner"
        self.actor_email = "owner@acme.test"
        self.row_scope: dict[str, str] = {}
        self._deals = deals
        self._rulebook_row = rulebook_row
        self.actor = type("Actor", (), {"is_demo": False, "actor_role": "owner", "actor_email": "owner@acme.test"})()

    def cached_reads(self):
        from contextlib import nullcontext

        return nullcontext()

    def workspace(self) -> dict:
        return {"team_id": self.team_id, "name": "Acme", "timezone": "America/Chicago"}

    def semantic_profile(self) -> dict:
        return dict(self._rulebook_row["profile"])

    def latest_rulebook_version(self, *, version: int | None = None) -> dict | None:
        if version is not None and version != self._rulebook_row["version"]:
            return None
        return dict(self._rulebook_row)

    def sync_state_map(self) -> dict[str, str]:
        return {"hubspot.portal_id": "123456", "hubspot.pipeline_id": "default", "hubspot.last_poll_at": "2026-11-18T12:00:00+00:00"}

    def deal_history_stream(self, properties=None):
        return []

    def rows(self, table: str, snapshot_id=None) -> list[dict]:
        if table == "deals":
            return deepcopy(self._deals)
        if table == "reps":
            return [{"email": "maya@acme.test", "name": "Maya"}]
        if table == "pipeline_stages":
            return [{"pipeline_id": "default", "pipeline_label": "Sales", "stage_id": "closedwon", "stage_label": "Closed won", "stage_class": "closed_won", "display_order": 1, "is_default_pipeline": True}]
        return []


def test_cross_package_rulebook_parity_and_explicit_override_provenance():
    deals = [
        {
            "hubspot_id": "d1",
            "dealname": "Acme Core Deal",
            "amount": Decimal("100000"),
            "dealstage": "Closed won",
            "dealstage_id": "closedwon",
            "pipeline_id": "default",
            "dealtype": "newbusiness",
            "owner_email": "maya@acme.test",
            "closedate": datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
            "createdate": datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
            "revenue_fields": {"amount": "100000"},
        },
        {
            "hubspot_id": "d2",
            "dealname": "Beta Multi-Year",
            "amount": Decimal("200000"),
            "dealstage": "Closed won",
            "dealstage_id": "closedwon",
            "pipeline_id": "default",
            "dealtype": "multi_year",
            "owner_email": "maya@acme.test",
            "closedate": datetime(2026, 11, 12, 12, 0, tzinfo=UTC),
            "createdate": datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
            "revenue_fields": {"amount": "200000"},
        },
        {
            "hubspot_id": "d3",
            "dealname": "Excluded Renewal",
            "amount": Decimal("50000"),
            "dealstage": "Closed won",
            "dealstage_id": "closedwon",
            "pipeline_id": "default",
            "dealtype": "renewal",
            "owner_email": "maya@acme.test",
            "closedate": datetime(2026, 11, 14, 12, 0, tzinfo=UTC),
            "createdate": datetime(2026, 10, 8, 12, 0, tzinfo=UTC),
            "revenue_fields": {"amount": "50000"},
        },
        {
            "hubspot_id": "d4",
            "dealname": "[Test] Sandbox Opportunity",
            "amount": Decimal("75000"),
            "dealstage": "Closed won",
            "dealstage_id": "closedwon",
            "pipeline_id": "default",
            "dealtype": "newbusiness",
            "owner_email": "maya@acme.test",
            "closedate": datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
            "createdate": datetime(2026, 10, 9, 12, 0, tzinfo=UTC),
            "revenue_fields": {"amount": "75000"},
        },
    ]
    rulebook_row = {
        "version": 2,
        "profile": {
            "fiscal_year_start_month": 2,
            "revenue_field": "amount",
            "currency_code": "USD",
            "default_pipeline_id": "default",
            "excluded_deal_types": ["renewal"],
            "excluded_stage_ids": [],
            "excluded_owner_emails": [],
            "dimension_mappings": {},
            "segments": {"enterprise": {"label": "Enterprise", "min_amount": 90000}},
            "calibration_status": "owner_confirmed",
        },
        "shared_rules": [
            _sample_rule("exclude_test_deals", step="scope", field="dealname", op="contains", value="[Test]"),
            _sample_rule(
                "annualize_multiyear",
                step="amount",
                field="dealtype",
                op="eq",
                value="multi_year",
                adjust={"multiply": 0.5},
            ),
        ],
        "note": "Exclude renewals & [Test], annualize multi-year to 50%",
        "created_by": "revops@acme.test",
    }
    reader = _StubRulebookReader(deals=deals, rulebook_row=rulebook_row)

    # 1. Sales Forecast engine helper projection inherits Rulebook v2
    rb = load_engine_rulebook(reader)
    fc_deals, fc_prov, fc_impacts = project_engine_deals_with_provenance(
        reader.rows("deals"),
        reader=reader,
        profile=rb,
        selected_pipeline="default",
        config={},
        row_scope=None,
    )
    assert [d["hubspot_id"] for d in fc_deals] == ["d1", "d2"]
    assert sum((Decimal(str(d["amount"])) for d in fc_deals), Decimal(0)) == Decimal("200000.00")
    assert all(d["segment"] == "Enterprise" for d in fc_deals)
    assert fc_prov["rulebook_version"] == 2
    assert fc_prov["overrides_rulebook"] is False
    assert fc_prov["inherited_shared_rule_ids"] == ["annualize_multiyear", "exclude_test_deals"]
    assert len(fc_impacts) == 2

    # 2. Sales Analytics (`run_revenue_pulse`) inherits the EXACT SAME Rulebook v2 -> $200,000 parity!
    sa_res = run_revenue_pulse(reader, quarter="FY27 Q4", as_of="2026-11-18", include_forward_coverage=False)
    assert sa_res["rulebook_version"] == 2
    assert sa_res["overrides_rulebook"]["overrides_rulebook"] is False
    assert sa_res["overrides_rulebook"]["inherited_shared_rule_ids"] == ["annualize_multiyear", "exclude_test_deals"]
    q4_row = sa_res["sections"]["sales_trends"]["rows"][-1]
    assert q4_row["won_count"] == 2
    assert q4_row["won_amount"] == Decimal("200000.00")

    # 3. Explicit package override marks `overrides_rulebook: True` with exact keys & rule IDs
    overridden = resolve_rulebook_inheritance(
        rb,
        package_config={"scope": {"revenue_field": "custom_fields.tcv", "include_deal_types": ["renewal"]}},
        package_overrides={"rules_disabled": ["annualize_multiyear"]},
    )
    assert overridden["overrides_rulebook"] is True
    assert overridden["overridden_keys"] == ["excluded_deal_types", "revenue_field"]
    assert overridden["overridden_rule_ids"] == ["annualize_multiyear"]
    assert overridden["inherited_shared_rule_ids"] == ["exclude_test_deals"]
    assert overridden["provenance"]["overrides_rulebook"] is True
    assert "v2" in overridden["provenance"]["summary"]


def test_applied_rules_digest_is_deterministic_and_sensitive():
    d1 = compute_applied_rules_digest(
        rulebook_version=2,
        effective_config={"slip_discount_pct": 10},
        effective_rules=[_sample_rule("r1", step="amount", adjust={"multiply": 0.5})],
        slot_sql={"amount": "SELECT hubspot_id, effective_amount AS forecast_amount FROM v_deals"},
    )
    d2 = compute_applied_rules_digest(
        rulebook_version=2,
        effective_config={"slip_discount_pct": 10},
        effective_rules=[_sample_rule("r1", step="amount", adjust={"multiply": 0.5})],
        slot_sql={"amount": "SELECT hubspot_id, effective_amount AS forecast_amount FROM v_deals"},
    )
    assert len(d1) == 64 and d1 == d2

    # Mutating rulebook version, rule, config, or bound slot SQL MUST change the digest
    d_ver = compute_applied_rules_digest(
        rulebook_version=3,
        effective_config={"slip_discount_pct": 10},
        effective_rules=[_sample_rule("r1", step="amount", adjust={"multiply": 0.5})],
        slot_sql={"amount": "SELECT hubspot_id, effective_amount AS forecast_amount FROM v_deals"},
    )
    d_sql = compute_applied_rules_digest(
        rulebook_version=2,
        effective_config={"slip_discount_pct": 10},
        effective_rules=[_sample_rule("r1", step="amount", adjust={"multiply": 0.5})],
        slot_sql={"amount": "SELECT hubspot_id, amount AS forecast_amount FROM v_deals_as_of"},
    )
    assert d_ver != d1 and d_sql != d1

    lineage = build_run_lineage(
        spec={
            "extends": "sales_forecast@v1",
            "config": {"slip_discount_pct": 10},
            "slots": {"amount": "custom_amt"},
            "queries": {"custom_amt": {"sql": "SELECT hubspot_id, effective_amount AS forecast_amount FROM v_deals"}},
        },
        rulebook_version=2,
        effective_rules=[_sample_rule("r1", step="amount", adjust={"multiply": 0.5})],
        rule_impacts={"p50_delta": -25000.0},
    )
    assert lineage["rulebook_version"] == 2
    assert lineage["parent_package_version"] == "sales_forecast@v1"
    assert lineage["applied_rules_digest"] == d1
    assert lineage["rule_impacts"] == {"p50_delta": -25000.0}


# ── 3. Sparse ID-Keyed Overrides & Override-Aware 3-Way Upgrade (AC-DEF-2) ───


def _base_forecast_spec() -> dict:
    return {
        "schema_version": 2,
        "title": "Sales Forecast",
        "summary": "Official forecast",
        "extends": "sales_forecast@v1",
        "config": {
            "slip_discount_pct": 0.0,
            "past_due_factor": 0.70,
            "agenda_weights": {"gap": 0.4, "risk": 0.6},
        },
        "rules": [
            _sample_rule("base_exclude_zero", step="scope", field="amount", op="lte", value=0),
            _sample_rule("base_whale_cap", step="amount", field="amount", op="gt", value=1000000, adjust={"cap": 1000000}),
        ],
        "slots": {},
        "queries": {},
        "views": [
            {
                "id": "overview",
                "title": "Overview",
                "mode": "blocks",
                "blocks": [
                    {"id": "kpi_strip", "kind": "kpi_strip", "title": "KPIs", "span": 12},
                    {"id": "open_deals", "kind": "table", "title": "Open Deals", "span": 12},
                ],
            }
        ],
        "workflows": [
            {
                "id": "weekly_call",
                "title": "Weekly Forecast Call",
                "description": "Prep brief",
                "prompt_template": "Review commit vs model P50.",
            }
        ],
    }


def test_sparse_overrides_roundtrip_is_100_percent_lossless():
    base = _base_forecast_spec()
    fork = deepcopy(base)
    fork["title"] = "Acme Forecast"
    fork["config"]["past_due_factor"] = 0.55
    fork["config"]["agenda_weights"]["risk"] = 0.75
    # Disable base_exclude_zero, modify base_whale_cap, add partner_boost
    fork["rules"][0]["enabled"] = False
    fork["rules"][1]["adjust"] = {"cap": 500000}
    fork["rules"].append(
        _sample_rule("partner_boost", step="amount", field="lead_source", op="eq", value="partner", adjust={"multiply": 1.25})
    )
    fork["slots"] = {"amount": "net_arr_slot"}
    fork["queries"] = {"net_arr_slot": {"sql": "SELECT hubspot_id, effective_amount AS forecast_amount FROM v_deals_as_of"}}
    fork["views"][0]["blocks"][1]["title"] = "Priority Deals"
    fork["views"][0]["blocks"].append({"id": "custom_callout", "kind": "callout", "template": "Custom note", "span": 12})
    fork["workflows"][0]["prompt_template"] = "Review commit vs P50 with partner boost."

    overrides = compute_spec_overrides(base, fork)
    assert overrides["config_overrides"] == {"agenda_weights": {"risk": 0.75}, "past_due_factor": 0.55}
    assert overrides["rules_disabled"] == ["base_exclude_zero"]
    assert "base_whale_cap" in overrides["rules_modified"]
    assert [r["id"] for r in overrides["rules_added"]] == ["partner_boost"]
    assert overrides["slot_bindings"] == {"amount": "net_arr_slot"}
    assert "overview" in overrides["views_overrides"]
    assert "open_deals" in overrides["views_overrides"]["overview"]["blocks_overrides"]
    assert "custom_callout" in overrides["views_overrides"]["overview"]["blocks_overrides"]
    assert "weekly_call" in overrides["workflows_overrides"]

    # Exact lossless reconstruction!
    reconstructed = apply_spec_overrides(base, overrides)
    assert reconstructed == fork


def test_id_keyed_three_way_upgrade_merges_independently_and_flags_same_id_conflicts():
    base = _base_forecast_spec()

    # Fork customizes rule `base_whale_cap`, adds `partner_boost`, and renames block `open_deals`
    fork = deepcopy(base)
    fork["rules"][1]["adjust"] = {"cap": 500000}
    fork["rules"].append(
        _sample_rule("partner_boost", step="amount", field="lead_source", op="eq", value="partner", adjust={"multiply": 1.25})
    )
    fork["views"][0]["blocks"][1]["title"] = "Acme Open Deals"

    # Case 1: Upstream modifies `base_exclude_zero`, adds `upstream_new_rule`, and adds block `risk_banner` -> CLEAN MERGE!
    target_clean = deepcopy(base)
    target_clean["rules"][0]["reason"] = "Updated upstream exclusion rationale"
    target_clean["rules"].append(_sample_rule("upstream_new_rule", step="scope", field="dealname", op="contains", value="DO_NOT_COUNT"))
    target_clean["views"][0]["blocks"].append({"id": "risk_banner", "kind": "callout", "template": "Upstream banner", "span": 12})

    clean_preview = preview_upgrade(base_upstream=base, current_fork=fork, target_upstream=target_clean)
    assert clean_preview.clean_merge is True
    assert clean_preview.conflicts == ()
    merged_rule_ids = [r["id"] for r in clean_preview.candidate_spec["rules"]]
    assert set(merged_rule_ids) == {"base_exclude_zero", "base_whale_cap", "upstream_new_rule", "partner_boost"}
    whale = next(r for r in clean_preview.candidate_spec["rules"] if r["id"] == "base_whale_cap")
    assert whale["adjust"] == {"cap": 500000}  # Fork override preserved!
    excl = next(r for r in clean_preview.candidate_spec["rules"] if r["id"] == "base_exclude_zero")
    assert excl["reason"] == "Updated upstream exclusion rationale"  # Upstream improvement adopted!
    merged_block_ids = [b["id"] for b in clean_preview.candidate_spec["views"][0]["blocks"]]
    assert merged_block_ids == ["kpi_strip", "open_deals", "risk_banner"]
    assert clean_preview.candidate_spec["views"][0]["blocks"][1]["title"] == "Acme Open Deals"
    assert clean_preview.rebased_overrides["rules_modified"]["base_whale_cap"]["adjust"] == {"cap": 500000}

    # Case 2: Upstream ALSO modifies `base_whale_cap` -> explicit conflict on `rules.base_whale_cap`!
    target_conflict = deepcopy(base)
    target_conflict["rules"][1]["adjust"] = {"cap": 750000}
    conflict_preview = preview_upgrade(base_upstream=base, current_fork=fork, target_upstream=target_conflict)
    assert conflict_preview.clean_merge is False
    assert "rules.base_whale_cap" in conflict_preview.conflicts
    # Fork override is preserved until owner resolves the conflict
    whale_conf = next(r for r in conflict_preview.candidate_spec["rules"] if r["id"] == "base_whale_cap")
    assert whale_conf["adjust"] == {"cap": 500000}


def test_git_yaml_helpers_and_cli_fork_upgrade_roundtrip(tmp_path: Path):
    # Test overrides.yaml & rules.yaml YAML helpers
    rules_in = [_sample_rule("r_one", step="scope"), _sample_rule("r_two", step="amount", adjust={"cap": 250000})]
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(dump_rules_yaml(rules_in), encoding="utf-8")
    assert load_rules_yaml(rules_path) == rules_in

    ov_in = {"override_schema_version": 1, "parent": "sales_forecast@v1", "config_overrides": {"past_due_factor": 0.6}}
    ov_path = tmp_path / "overrides.yaml"
    ov_path.write_text(dump_overrides_yaml(ov_in), encoding="utf-8")
    assert load_overrides_yaml(ov_path) == ov_in

    # Test `forkops pull sales_forecast --fork acme_fc` scaffolds `.forkops/upstream_base.yaml` + `overrides.yaml`
    rc_pull = cli_main(["pull", "sales_forecast", "--fork", "acme_fc", "--dir", str(tmp_path)])
    assert rc_pull == 0
    fork_dir = tmp_path / "acme_fc"
    assert (fork_dir / ".forkops" / "upstream_base.yaml").is_file()
    assert (fork_dir / "overrides.yaml").is_file()
    assert not (fork_dir / "engine").exists()

    # Add custom rules.yaml + edit config.yaml and verify `forkops upgrade --preview` succeeds cleanly
    (fork_dir / "rules.yaml").write_text(dump_rules_yaml(rules_in), encoding="utf-8")
    cfg_path = fork_dir / "config.yaml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    cfg["past_due_factor"] = 0.6
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    rc_upg = cli_main(["upgrade", str(fork_dir), "--preview"])
    assert rc_upg == 0
    compiled = dir_to_spec(fork_dir, validate=True)
    assert compiled.spec["config"]["past_due_factor"] == 0.6
    # Verify spec_to_dir does not clobber rules.yaml / overrides.yaml during unrelated spec updates
    spec_to_dir(compiled.spec, name="acme_fc", version="v1", out_dir=fork_dir)
    assert (fork_dir / "rules.yaml").is_file()
    assert (fork_dir / "overrides.yaml").is_file()
