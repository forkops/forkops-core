"""RevOps Variance & Universal Invariant Test Suite across 8 Synthetic Company Archetypes.

Verifies ForkOps Core v1 handles extreme customer heterogeneity (7-person seed startups,
high-velocity PLG/SMB, 50-person multi-motion SaaS, non-SaaS agencies, 500-person
enterprise scale-ups with 200+ custom properties & multi-currency, international orgs,
dirty CRM migrations, and permission-restricted reps) cleanly with zero crashes,
zero PII ingestion, and deterministic math across all engines.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from packages.revenue_pulse.engine import (
    compute as rp_compute,
)
from packages.revenue_pulse.engine import (
    historical_pacing,
    movement,
    overview,
    sample_goals,
)
from packages.revenue_pulse.engine.pulse_adapter import load_package_config, run_revenue_pulse
from tests.variance.portal_zoo import (
    ALL_ARCHETYPE_NAMES,
    AS_OF_DATE,
    AS_OF_DT,
    MockHubSpotPortal,
    build_archetype,
    build_profiler_inputs,
)

from forkops_core.connectors.hubspot import (
    HubSpotConnector,
    HubSpotPrivateAppAuth,
)
from forkops_core.connectors.hubspot.custom_fields import (
    MAX_CUSTOM_PROPERTIES,
    select_safe_custom_properties,
)
from forkops_core.connectors.hubspot.revops_objects import normalize_pipeline_stages
from forkops_core.connectors.sync.engine import SyncEngine
from forkops_core.connectors.sync.profiler import refresh_workspace_semantic_profile
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.packages import get_base_engine
from forkops_core.packages.semantic_profile import profile_portal, validate_semantic_profile

RP_SETTINGS = load_package_config()


@pytest.mark.parametrize("archetype_name", ALL_ARCHETYPE_NAMES)
def test_custom_property_cap_preserves_revops_fields_and_blocks_pii(archetype_name: str):
    spec = build_archetype(archetype_name)
    selected = select_safe_custom_properties("deals", spec.deal_properties)
    names = {s.name for s in selected}

    assert len(selected) <= MAX_CUSTOM_PROPERTIES
    assert spec.expected_surviving_properties <= names, (
        f"{archetype_name}: dropped essential/RevOps properties: "
        f"{sorted(spec.expected_surviving_properties - names)}"
    )
    assert names.isdisjoint(spec.forbidden_pii_properties), (
        f"{archetype_name}: PII leaked through custom property filter: "
        f"{sorted(names & spec.forbidden_pii_properties)}"
    )


@pytest.mark.parametrize("archetype_name", ALL_ARCHETYPE_NAMES)
def test_hubspot_stage_classification_respects_is_closed_and_probability(archetype_name: str):
    spec = build_archetype(archetype_name)
    portal = MockHubSpotPortal(spec)
    connector = HubSpotConnector(
        uuid4(),
        HubSpotPrivateAppAuth(access_token="pat-test-token"),
        transport=httpx.MockTransport(portal),
        sleep=lambda _: None,
    )
    raw_pipelines = connector.fetch_pipelines_and_stages()
    stage_rows = normalize_pipeline_stages(
        raw_pipelines,
        default_pipeline_id=spec.active_pipeline_id,
        synced_at=AS_OF_DT,
    )
    details = {
        s["stage_id"]: s
        for s in stage_rows
        if s["pipeline_id"] == spec.active_pipeline_id
    }

    for open_zero_id in spec.expected_zero_prob_open_stage_ids:
        assert details[open_zero_id]["stage_class"] == "open"
        assert details[open_zero_id]["stage_label"] != "Closed lost"

    assert all(d["stage_class"] in {"open", "closed_won", "closed_lost"} for d in details.values())


@pytest.mark.parametrize("archetype_name", ALL_ARCHETYPE_NAMES)
def test_portal_profiler_invariants_signal_recall_and_zero_pii_fingerprint(archetype_name: str):
    spec = build_archetype(archetype_name)
    kwargs = build_profiler_inputs(spec)
    audit = profile_portal(**kwargs)
    audit_repeat = profile_portal(**kwargs)

    assert audit == audit_repeat
    validated = validate_semantic_profile(audit["inferred_profile"])
    assert validated["fiscal_year_start_month"] in range(1, 13)
    assert len(audit["questions"]) <= 4
    assert isinstance(audit["summary"], str) and audit["summary"]

    stats = audit["stats"]
    for key in (
        "acv_p10",
        "acv_p50",
        "acv_p90",
        "cycle_days_p50",
        "open_pipeline_total",
        "custom_field_count",
        "currency_count",
    ):
        assert key in stats
        assert stats[key] is None or isinstance(stats[key], (int, float))
    if stats["acv_p10"] is not None and stats["acv_p90"] is not None:
        assert stats["acv_p10"] <= stats["acv_p50"] <= stats["acv_p90"]
    assert "@" not in json.dumps(stats)

    found_q_ids = {q["id"] for q in audit["questions"]}
    assert spec.expected_question_ids <= found_q_ids, (
        f"{archetype_name}: profiler missed expected questions {spec.expected_question_ids - found_q_ids}; "
        f"got {found_q_ids}"
    )
    hygiene_blob = " | ".join(audit["hygiene_notes"])
    for needle in spec.expected_hygiene_substrings:
        assert needle in hygiene_blob, f"{archetype_name}: missing hygiene note {needle!r} in {hygiene_blob!r}"


def test_domain_deduction_hub_domain_precedence_freemail_and_mixed_agency_guard():
    a1 = profile_portal(
        deals=[],
        reps=[{"email": "founder@gmail.com", "name": "Founder"}],
        workspace_name="https://www.AcmeRobotics.io/",
    )
    assert a1["business_context"]["company_domain"] == "acmerobotics.io"
    assert a1["business_context"]["domain_source"] == "workspace_hub_domain"

    a2 = profile_portal(
        deals=[],
        reps=[{"email": "solo@gmail.com", "name": "Solo"}, {"email": "co@outlook.com", "name": "Co"}],
        workspace_name="HubSpot 123456",
    )
    assert a2["business_context"]["company_domain"] is None

    a3 = profile_portal(
        deals=[],
        reps=[{"email": "a@alpha.io", "name": "A"}, {"email": "b@beta.io", "name": "B"}],
        workspace_name="Mixed Portal",
    )
    assert a3["business_context"]["company_domain"] is None


@pytest.mark.parametrize("archetype_name", ALL_ARCHETYPE_NAMES)
def test_revenue_pulse_math_invariants_across_all_archetypes(archetype_name: str):
    spec = build_archetype(archetype_name)
    pipeline_deals = [d for d in spec.deals if d["pipeline_id"] == spec.active_pipeline_id]
    schema = dict(RP_SETTINGS["dimensions"])
    if spec.company_access:
        schema |= RP_SETTINGS["company_dimensions"]

    trends = rp_compute.sales_trends(
        pipeline_deals, AS_OF_DATE, RP_SETTINGS, "999001", fy_start_month=spec.fy_start_month
    )
    wins = rp_compute.where_we_win(
        pipeline_deals,
        AS_OF_DATE,
        RP_SETTINGS,
        "999001",
        schema,
        spec.company_access,
        fy_start_month=spec.fy_start_month,
    )
    pacing = historical_pacing.compute(
        pipeline_deals,
        AS_OF_DATE,
        portal="999001",
        covered_from=AS_OF_DATE - timedelta(days=365),
        fy_start_month=spec.fy_start_month,
    )
    sg = sample_goals.sample_quotas(
        pipeline_deals,
        spec.reps,
        pacing["period"],
        RP_SETTINGS["sample_goals"],
        fy_start_month=spec.fy_start_month,
    )
    ov = overview.summary(
        pacing,
        {"rows": [], "goal_basis": "sample", "sample_goals": sg},
        trends,
        AS_OF_DATE.isoformat(),
        RP_SETTINGS,
    )

    assert trends == rp_compute.sales_trends(
        pipeline_deals, AS_OF_DATE, RP_SETTINGS, "999001", fy_start_month=spec.fy_start_month
    )
    assert wins == rp_compute.where_we_win(
        pipeline_deals,
        AS_OF_DATE,
        RP_SETTINGS,
        "999001",
        schema,
        spec.company_access,
        fy_start_month=spec.fy_start_month,
    )
    assert ov["calendar"]["period"] == pacing["period"]

    lineage_won = [d for d in wins["lineage"] if d["dealstage"] == "Closed won"]
    assert len(lineage_won) == wins["overall"]["won_count"]
    priced_lineage_won = [d["amount"] for d in lineage_won if d["amount"] is not None]
    assert sum(priced_lineage_won, Decimal(0)) == wins["overall"]["known_won_amount"]
    if len(priced_lineage_won) == len(lineage_won) and wins["overall"]["won_amount"] is not None:
        assert sum(priced_lineage_won, Decimal(0)) == wins["overall"]["won_amount"]

    minimum = RP_SETTINGS["minimum_closed_deals"]
    for row in wins["rows"]:
        if row["closed_count"] < minimum:
            assert row["win_rate"] is None and row["status"] == "cannot_compute"
        else:
            assert Decimal(0) <= row["win_rate"] <= Decimal(1)

    size_buckets = {
        r["value"]
        for r in wins["rows"]
        if r["dimension"] == "deal_size_band" and r["value"] != "(missing)"
    }
    if spec.expected_adaptive_band_spread:
        assert len(size_buckets) >= 3

    if not spec.company_access:
        cov = {f["dimension"]: f for f in wins["field_coverage"]}
        assert cov["company_industry"]["status"] == "needs company access"
        assert cov["company_size"]["status"] == "needs company access"

    bounds = movement.window_boundaries(None, AS_OF_DATE, fy_start_month=spec.fy_start_month)
    bridge = movement.compute_movement(
        start_deals=pipeline_deals,
        end_deals=pipeline_deals,
        period=bounds["period"],
        window="qtd",
        t_start=AS_OF_DT - timedelta(days=7),
        t_end=AS_OF_DT,
        pipeline_id=spec.active_pipeline_id,
        portal_id="999001",
        fy_start_month=spec.fy_start_month,
    )
    assert bridge["status"] == "ok"
    assert bridge["net_change"] == Decimal(0)
    assert bridge["start_open"] == bridge["end_open"]


@pytest.mark.parametrize(
    "archetype_name",
    ("seed_7p", "plg_smb", "non_saas_agency", "enterprise_500p", "restricted_rep"),
)
def test_full_stack_connector_sync_profiler_and_engines_across_archetypes(pg_conn, archetype_name: str):
    spec = build_archetype(archetype_name)
    team_id = uuid4()
    store = Store(pg_conn, team_id)
    store.ensure_workspace(name=spec.name)

    portal = MockHubSpotPortal(spec)
    connector = HubSpotConnector(
        team_id,
        HubSpotPrivateAppAuth(access_token="pat-test-token"),
        transport=httpx.MockTransport(portal),
        sleep=lambda _: None,
    )
    summary = SyncEngine(store, connector, now=lambda: AS_OF_DT).run_sync(
        reconcile=False,
        include_history=True,
        take_snapshot=True,
    )
    assert summary.deals_upserted == len(spec.deals)

    prof = refresh_workspace_semantic_profile(store)
    assert prof is not None

    reader = Reader(pg_conn, team_id)
    rp = run_revenue_pulse(reader, as_of=AS_OF_DATE)
    assert rp["citation"] == "revenue_pulse@v1"

    for slug in ("ml_forecast", "play_calling", "mbr_qbr", "territory_design"):
        eng = get_base_engine(slug)
        assert eng is not None
        out = eng.compute_fn(reader, as_of=AS_OF_DATE.isoformat())
        assert isinstance(out, dict)
        assert out.get("headline")
        assert isinstance(out.get("outputs"), list)
