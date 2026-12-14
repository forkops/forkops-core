"""Synthetic HubSpot Portal Zoo: 8 canonical RevOps company archetypes.

Designed to test ForkOps across extreme real-world company variance (7-person seed
startups to 500-person enterprise scale-ups, PLG, non-SaaS agencies, international
orgs, dirty CRM migrations, and restricted user-level OAuth) with zero bloat or
live network calls. Add Archetype #9+ here whenever a live customer surfaces a new
structural quirk.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from forkops_core.time import DEFAULT_TZ as TZ

AS_OF_DT = datetime(2026, 11, 18, 12, 0, tzinfo=TZ)
AS_OF_DATE = date(2026, 11, 18)


@dataclass(frozen=True)
class ArchetypeSpec:
    name: str
    summary: str
    active_pipeline_id: str
    pipelines: list[dict[str, Any]]
    stages_by_pipeline: dict[str, list[dict[str, Any]]]
    reps: list[dict[str, Any]]
    companies: list[dict[str, Any]]
    deals: list[dict[str, Any]]
    deal_properties: list[dict[str, Any]]
    company_properties: list[dict[str, Any]] = field(default_factory=list)
    forecasts: list[dict[str, Any]] = field(default_factory=list)
    company_access: bool = True
    fy_start_month: int = 2
    expected_question_ids: frozenset[str] = frozenset()
    expected_hygiene_substrings: tuple[str, ...] = ()
    expected_adaptive_band_spread: bool = False
    expected_zero_prob_open_stage_ids: frozenset[str] = frozenset()
    expected_surviving_properties: frozenset[str] = frozenset()
    forbidden_pii_properties: frozenset[str] = frozenset()


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _stage_map_for(stages: list[dict[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for st in stages:
        meta = st.get("metadata") or {}
        is_closed_raw = meta.get("isClosed")
        is_closed = (
            is_closed_raw if isinstance(is_closed_raw, bool)
            else str(is_closed_raw).lower() == "true"
            if is_closed_raw is not None else None
        )
        prob = meta.get("probability")
        label = str(st["label"])
        if prob is not None and is_closed is not False:
            p = Decimal(str(prob))
            if p == 1:
                label = "Closed won"
            elif p == 0:
                label = "Closed lost"
        out[str(st["id"])] = label
    return out


def _make_deal(
    deal_id: str,
    *,
    name: str,
    amount: int | float | Decimal | None,
    createdate: datetime,
    closedate: datetime | None,
    stage_id: str,
    stage_label: str,
    pipeline_id: str = "default",
    owner_id: str = "1",
    owner_email: str = "rep1@example.test",
    dealtype: str | None = "newbusiness",
    segment: str | None = None,
    company_id: str | None = None,
    company_industry: str | None = None,
    company_size: int | None = None,
    custom_fields: dict[str, Any] | None = None,
    original_source: str | None = None,
) -> dict[str, Any]:
    cf = dict(custom_fields or {})
    rf: dict[str, Any] = {}
    if amount is not None:
        rf["amount"] = str(amount)
    if dealtype:
        rf["deal_type"] = dealtype
    if original_source:
        rf["original_source"] = original_source
    if company_id:
        rf["primary_company_id"] = company_id
    if company_industry:
        rf["company_industry"] = company_industry
    if company_size is not None:
        rf["company_size"] = str(company_size)
    if "amount_in_home_currency" in cf:
        rf["amount_in_home_currency"] = str(cf["amount_in_home_currency"])
    if "deal_currency_code" in cf:
        rf["deal_currency_code"] = str(cf["deal_currency_code"])

    return {
        "hubspot_id": deal_id,
        "dealname": name,
        "amount": Decimal(str(amount)) if amount is not None else None,
        "closedate": closedate,
        "createdate": createdate,
        "dealstage_id": stage_id,
        "dealstage": stage_label,
        "pipeline_id": pipeline_id,
        "owner_id": owner_id,
        "owner_email": owner_email,
        "dealtype": dealtype,
        "segment": segment,
        "primary_company_id": company_id,
        "revenue_fields": rf,
        "custom_fields": cf,
        "lastmodified": AS_OF_DT,
    }


def _prop(
    name: str,
    label: str | None = None,
    *,
    ptype: str = "string",
    custom: bool = True,
    options: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": name,
        "label": label or name.replace("_", " ").title(),
        "type": ptype,
        "hubspotDefined": not custom,
    }
    if options is not None:
        row["options"] = options
    return row


def _field_catalog_from_props(
    props: list[dict[str, Any]],
    deals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    total = len(deals)
    out: list[dict[str, Any]] = []
    for p in props:
        name = p["name"]
        filled = sum(1 for d in deals if (d.get("custom_fields") or {}).get(name) not in (None, ""))
        out.append({
            "object_type": "deals",
            "property_name": name,
            "label": p["label"],
            "field_type": p["type"],
            "options": p.get("options"),
            "non_null_count": filled,
            "total_count": total,
        })
    return out


# ---------------------------------------------------------------------------
# 8 Canonical Company Archetypes
# ---------------------------------------------------------------------------


def _seed_7p() -> ArchetypeSpec:
    """7-person founder-led startup: low volume, 1 quarter history, no companies, no goals."""
    stages = [
        {"id": "intro", "label": "Intro Call", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.2"}},
        {"id": "pilot", "label": "Pilot", "displayOrder": 1, "metadata": {"isClosed": "false", "probability": "0.6"}},
        {"id": "closedwon", "label": "Closed Won", "displayOrder": 2, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "closedlost", "label": "Closed Lost", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": "10", "email": "founder@seed7.test", "name": "Alex Founder"},
        {"hubspot_owner_id": "11", "email": "ae1@seed7.test", "name": "Sam FirstAE"},
    ]
    deals = []
    # Only 4 closed-won, 3 closed-lost, 8 open across ~1 quarter
    amounts = [6000, 8500, 11000, 14000, 7500, 9000, 12000]
    for i, amt in enumerate(amounts):
        won = i < 4
        close_dt = AS_OF_DT - timedelta(days=5 + i * 8)
        deals.append(_make_deal(
            str(100 + i),
            name=f"Seed Customer {i}",
            amount=amt,
            createdate=close_dt - timedelta(days=18 + (i % 7)),
            closedate=close_dt,
            stage_id="closedwon" if won else "closedlost",
            stage_label="Closed won" if won else "Closed lost",
            owner_id="10" if i % 2 == 0 else "11",
            owner_email="founder@seed7.test" if i % 2 == 0 else "ae1@seed7.test",
            dealtype=None,
        ))
    for i in range(8):
        deals.append(_make_deal(
            str(150 + i),
            name=f"Seed Open {i}",
            amount=7000 + i * 1000,
            createdate=AS_OF_DT - timedelta(days=10 + i * 2),
            closedate=AS_OF_DT + timedelta(days=12 + i * 5),
            stage_id="pilot" if i < 4 else "intro",
            stage_label="Pilot" if i < 4 else "Intro Call",
            owner_id="10" if i % 2 == 0 else "11",
            owner_email="founder@seed7.test" if i % 2 == 0 else "ae1@seed7.test",
            dealtype=None,
        ))
    return ArchetypeSpec(
        name="seed_7p",
        summary="7-person founder-led seed startup (15 deals, no companies, 1Q history)",
        active_pipeline_id="default",
        pipelines=[{"id": "default", "label": "Sales Pipeline", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"default": stages},
        reps=reps,
        companies=[],
        deals=deals,
        deal_properties=[],
        company_access=False,
    )


def _plg_smb() -> ArchetypeSpec:
    """High-velocity PLG / SMB: sub-$5K ACVs, 7-day cycle, 0% open 'Free Trial' stage."""
    stages = [
        {"id": "free_trial", "label": "Free Trial", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.0"}},
        {"id": "pql", "label": "Product Qualified", "displayOrder": 1, "metadata": {"isClosed": "false", "probability": "0.3"}},
        {"id": "checkout", "label": "Checkout Sent", "displayOrder": 2, "metadata": {"isClosed": "false", "probability": "0.7"}},
        {"id": "closedwon", "label": "Closed Won", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "closedlost", "label": "Closed Lost", "displayOrder": 4, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": f"2{i}", "email": f"rep{i}@plg.test", "name": f"PLG Rep {i}"}
        for i in range(4)
    ]
    companies = [
        {"hubspot_id": f"c20{i}", "name": f"Shop {i}", "industry": "RETAIL" if i % 2 == 0 else "SOFTWARE",
         "numberofemployees": 12 + i * 8, "city": "Austin", "state": "TX", "country": "US", "postal_code": "78701", "custom_fields": {}}
        for i in range(10)
    ]
    props = [
        _prop("plan_tier", "Plan Tier", ptype="enumeration"),
        _prop("hs_analytics_source", "Original Source", ptype="enumeration", custom=False),
    ]
    deals = []
    # 120 closed deals spanning 5 quarters + 40 open deals (including 15 in 0% open Free Trial)
    acvs = [480, 960, 1440, 2100, 3200, 4800, 6500]
    for i in range(120):
        won = (i % 5) != 0
        close_dt = AS_OF_DT - timedelta(days=(i * 3) % 340 + 1)
        cid = f"c20{i % 10}"
        amt = acvs[i % len(acvs)]
        deals.append(_make_deal(
            str(2000 + i),
            name=f"PLG Upgrade {i}",
            amount=amt,
            createdate=close_dt - timedelta(days=3 + (i % 9)),
            closedate=close_dt,
            stage_id="closedwon" if won else "closedlost",
            stage_label="Closed won" if won else "Closed lost",
            owner_id=f"2{i % 4}",
            owner_email=f"rep{i % 4}@plg.test",
            company_id=cid,
            company_industry="RETAIL" if (i % 10) % 2 == 0 else "SOFTWARE",
            company_size=12 + (i % 10) * 8,
            original_source="ORGANIC_SEARCH" if i % 2 == 0 else "PAID_SEARCH",
            custom_fields={"plan_tier": "Pro" if amt < 2500 else "Team", "deal_currency_code": "USD"},
        ))
    for i in range(40):
        st = stages[0] if i < 15 else (stages[1] if i < 30 else stages[2])
        deals.append(_make_deal(
            str(2500 + i),
            name=f"PLG Active {i}",
            amount=acvs[i % len(acvs)],
            createdate=AS_OF_DT - timedelta(days=2 + (i % 10)),
            closedate=AS_OF_DT + timedelta(days=5 + (i % 20)),
            stage_id=st["id"],
            stage_label=st["label"],
            owner_id=f"2{i % 4}",
            owner_email=f"rep{i % 4}@plg.test",
            company_id=f"c20{i % 10}",
            original_source="ORGANIC_SEARCH",
            custom_fields={"plan_tier": "Pro" if i % 2 == 0 else "Team", "deal_currency_code": "USD"},
        ))
    return ArchetypeSpec(
        name="plg_smb",
        summary="High-velocity PLG/SMB ($480-$6.5K ACV, 7-day cycle, 0% open Free Trial stage)",
        active_pipeline_id="default",
        pipelines=[{"id": "default", "label": "Self-Serve & Inside", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"default": stages},
        reps=reps,
        companies=companies,
        deals=deals,
        deal_properties=props,
        expected_adaptive_band_spread=True,
        expected_zero_prob_open_stage_ids=frozenset({"free_trial"}),
    )


def _midmarket_50p() -> ArchetypeSpec:
    """50-person multi-motion SaaS: 2 pipelines, custom ARR != TCV amount, mixed renewals, Jan 1 FY."""
    stages = [
        {"id": "disc", "label": "Discovery", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.2"}},
        {"id": "eval", "label": "Evaluation", "displayOrder": 1, "metadata": {"isClosed": "false", "probability": "0.5"}},
        {"id": "neg", "label": "Negotiation", "displayOrder": 2, "metadata": {"isClosed": "false", "probability": "0.8"}},
        {"id": "won", "label": "Closed Won", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "lost", "label": "Closed Lost", "displayOrder": 4, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": f"3{i}", "email": f"ae{i}@mm50.test", "name": f"MM AE {i}"}
        for i in range(6)
    ]
    companies = [
        {"hubspot_id": f"c30{i}", "name": f"MidCo {i}", "industry": "FINTECH" if i % 2 == 0 else "HEALTHCARE",
         "numberofemployees": 150 + i * 75, "city": "Chicago", "state": "IL" if i % 2 == 0 else "NY",
         "country": "US", "postal_code": "60601", "custom_fields": {}}
        for i in range(12)
    ]
    props = [
        _prop("net_new_arr", "Net New ARR", ptype="number"),
        _prop("customer_tier", "Customer Tier", ptype="enumeration"),
        _prop("sales_region", "Sales Region", ptype="enumeration"),
        _prop("deal_currency_code", "Currency", ptype="string", custom=False),
    ]
    deals = []
    for i in range(48):
        won = i % 3 != 2
        close_dt = AS_OF_DT - timedelta(days=4 + (i * 6) % 280)
        tcv = 90000 + (i % 5) * 30000  # 3-year TCV in amount
        arr = tcv // 3  # 1-year ARR in custom property (diverges by 67%)
        dtype = "existingbusiness" if i % 4 == 0 else "newbusiness"
        deals.append(_make_deal(
            str(3000 + i),
            name=f"MM Deal {i}",
            amount=tcv,
            createdate=close_dt - timedelta(days=38 + (i % 15)),
            closedate=close_dt,
            stage_id="won" if won else "lost",
            stage_label="Closed won" if won else "Closed lost",
            pipeline_id="sales",
            owner_id=f"3{i % 6}",
            owner_email=f"ae{i % 6}@mm50.test",
            dealtype=dtype,
            company_id=f"c30{i % 12}",
            company_industry="FINTECH" if (i % 12) % 2 == 0 else "HEALTHCARE",
            company_size=150 + (i % 12) * 75,
            custom_fields={
                "net_new_arr": str(arr),
                "customer_tier": "Mid-Market" if i % 2 == 0 else "Growth",
                "sales_region": "Midwest" if i % 2 == 0 else "Northeast",
                "deal_currency_code": "USD",
            },
        ))
    # Secondary renewals pipeline deals
    for i in range(16):
        deals.append(_make_deal(
            str(3500 + i),
            name=f"Renewal {i}",
            amount=45000,
            createdate=AS_OF_DT - timedelta(days=60),
            closedate=AS_OF_DT + timedelta(days=20),
            stage_id="eval",
            stage_label="Evaluation",
            pipeline_id="renewals",
            owner_id="30",
            owner_email="ae0@mm50.test",
            dealtype="renewal",
            custom_fields={"net_new_arr": "15000", "deal_currency_code": "USD"},
        ))
    forecasts = [
        {"period_start": date(2026, 1, 1), "period_end": date(2026, 3, 31), "pipeline_id": "sales", "amount": 500000},
        {"period_start": date(2026, 4, 1), "period_end": date(2026, 6, 30), "pipeline_id": "sales", "amount": 550000},
        {"period_start": date(2026, 10, 1), "period_end": date(2026, 12, 31), "pipeline_id": "sales", "amount": 600000},
    ]
    return ArchetypeSpec(
        name="midmarket_50p",
        summary="50-person multi-motion SaaS (2 pipelines, ARR != TCV, mixed renewals, Jan 1 FY)",
        active_pipeline_id="sales",
        pipelines=[
            {"id": "sales", "label": "Core Sales", "first_pass_deals": 48},
            {"id": "renewals", "label": "Renewals", "first_pass_deals": 16},
        ],
        stages_by_pipeline={"sales": stages, "renewals": stages},
        reps=reps,
        companies=companies,
        deals=deals,
        deal_properties=props,
        forecasts=forecasts,
        fy_start_month=1,
        expected_question_ids=frozenset({"revenue_metric", "deal_type_scope", "fiscal_year"}),
    )


def _non_saas_agency() -> ArchetypeSpec:
    """Non-SaaS services/agency: retainers + project builds, no companies or segments."""
    stages = [
        {"id": "brief", "label": "Creative Brief", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.25"}},
        {"id": "sow", "label": "SOW Out", "displayOrder": 1, "metadata": {"isClosed": "false", "probability": "0.65"}},
        {"id": "signed", "label": "SOW Signed", "displayOrder": 2, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "passed", "label": "Passed", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": "40", "email": "partner1@agency.test", "name": "Dana Partner"},
        {"hubspot_owner_id": "41", "email": "partner2@agency.test", "name": "Lee Partner"},
    ]
    props = [
        _prop("engagement_type", "Engagement Type", ptype="enumeration"),
        _prop("practice_vertical", "Practice Vertical", ptype="enumeration"),
    ]
    deals = []
    for i in range(28):
        won = i % 4 != 3
        close_dt = AS_OF_DT - timedelta(days=7 + i * 9)
        is_retainer = i % 2 == 0
        deals.append(_make_deal(
            str(4000 + i),
            name=f"Client Engagement {i}",
            amount=36000 if is_retainer else 18000,
            createdate=close_dt - timedelta(days=25),
            closedate=close_dt,
            stage_id="signed" if won else "passed",
            stage_label="Closed won" if won else "Closed lost",
            owner_id="40" if i % 2 == 0 else "41",
            owner_email="partner1@agency.test" if i % 2 == 0 else "partner2@agency.test",
            dealtype=None,
            custom_fields={
                "engagement_type": "Retainer" if is_retainer else "Fixed Project",
                "practice_vertical": "Brand" if i % 3 == 0 else "Web",
            },
        ))
    for i in range(10):
        deals.append(_make_deal(
            str(4500 + i),
            name=f"Open SOW {i}",
            amount=28000 + i * 3000,
            createdate=AS_OF_DT - timedelta(days=14),
            closedate=AS_OF_DT + timedelta(days=18),
            stage_id="sow" if i < 6 else "brief",
            stage_label="SOW Out" if i < 6 else "Creative Brief",
            owner_id="40" if i % 2 == 0 else "41",
            owner_email="partner1@agency.test" if i % 2 == 0 else "partner2@agency.test",
            dealtype=None,
            custom_fields={"engagement_type": "Retainer" if i % 2 == 0 else "Fixed Project"},
        ))
    return ArchetypeSpec(
        name="non_saas_agency",
        summary="Non-SaaS services agency (retainers/SOWs, no companies, custom home target)",
        active_pipeline_id="default",
        pipelines=[{"id": "default", "label": "Agency Pipeline", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"default": stages},
        reps=reps,
        companies=[],
        deals=deals,
        deal_properties=props,
    )


def _enterprise_500p() -> ArchetypeSpec:
    """500-person enterprise scale-up: 220+ properties (a..z), $150K-$850K ACV, multi-currency, 30 reps."""
    stages = [
        {"id": "s1", "label": "Qualification", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.1"}},
        {"id": "s2", "label": "Technical Validation", "displayOrder": 1, "metadata": {"isClosed": "false", "probability": "0.35"}},
        {"id": "s3", "label": "Procurement & Legal", "displayOrder": 2, "metadata": {"isClosed": "false", "probability": "0.75"}},
        {"id": "won", "label": "Closed Won", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "lost", "label": "Closed Lost", "displayOrder": 4, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": str(500 + i), "email": f"ent_ae_{i:02d}@scale500.test", "name": f"Ent AE {i:02d}"}
        for i in range(30)
    ]
    companies = [
        {"hubspot_id": f"c50{i}", "name": f"GlobalCorp {i}", "industry": "ENTERPRISE_SOFTWARE",
         "numberofemployees": 2500 + i * 500, "city": "San Francisco" if i % 3 == 0 else "London",
         "state": "CA" if i % 3 == 0 else "", "country": "US" if i % 3 == 0 else "GB",
         "postal_code": "94105", "custom_fields": {}}
        for i in range(15)
    ]
    # 190 noisy 'a_' custom fields + critical n..z RevOps fields + standard currency fields + PII traps
    props = [_prop(f"a_legacy_flag_{i:03d}", f"Legacy Flag {i:03d}") for i in range(190)]
    props.extend([
        _prop("amount_in_home_currency", "Amount in Company Currency", ptype="number", custom=False),
        _prop("deal_currency_code", "Currency", ptype="string", custom=False),
        _prop("hs_analytics_source", "Original Source", ptype="enumeration", custom=False),
        _prop("net_new_arr", "Net New ARR", ptype="number"),
        _prop("product_line", "Product Line", ptype="enumeration"),
        _prop("region", "Sales Region", ptype="enumeration"),
        _prop("sales_motion", "Sales Motion", ptype="enumeration"),
        _prop("segment", "Enterprise Segment", ptype="enumeration"),
        _prop("territory", "Territory", ptype="enumeration"),
        _prop("use_case", "Use Case", ptype="enumeration"),
        # PII traps that must NEVER be selected
        _prop("customer_email", "Customer Email"),
        _prop("billing_addr", "Billing Address"),
        _prop("call_transcript", "Call Transcript"),
    ])
    acvs = [150000, 220000, 310000, 480000, 650000, 850000]
    currencies = [("USD", Decimal("1.0")), ("EUR", Decimal("1.08")), ("GBP", Decimal("1.26"))]
    deals = []
    for i in range(45):
        won = i % 3 != 2
        close_dt = AS_OF_DT - timedelta(days=8 + i * 7)
        cc, fx = currencies[i % 3]
        raw_amt = acvs[i % len(acvs)]
        home_amt = int(Decimal(raw_amt) * fx)
        deals.append(_make_deal(
            str(5000 + i),
            name=f"Enterprise Deal {i}",
            amount=raw_amt,
            createdate=close_dt - timedelta(days=145 + (i % 30)),
            closedate=close_dt,
            stage_id="won" if won else "lost",
            stage_label="Closed won" if won else "Closed lost",
            pipeline_id="enterprise",
            owner_id=str(500 + (i % 30)),
            owner_email=f"ent_ae_{i % 30:02d}@scale500.test",
            segment="Strategic" if raw_amt >= 400000 else "Enterprise",
            company_id=f"c50{i % 15}",
            company_industry="ENTERPRISE_SOFTWARE",
            company_size=2500 + (i % 15) * 500,
            custom_fields={
                "deal_currency_code": cc,
                "amount_in_home_currency": str(home_amt),
                "net_new_arr": str(home_amt),
                "region": "NA" if cc == "USD" else "EMEA",
                "territory": "West" if i % 2 == 0 else "UK-DACH",
                "product_line": "Platform" if i % 2 == 0 else "Analytics",
                "use_case": "Governance" if i % 2 == 0 else "Forecasting",
            },
        ))
    for i in range(18):
        cc, fx = currencies[i % 3]
        raw_amt = acvs[i % len(acvs)]
        home_amt = int(Decimal(raw_amt) * fx)
        deals.append(_make_deal(
            str(5500 + i),
            name=f"Enterprise Open {i}",
            amount=raw_amt,
            createdate=AS_OF_DT - timedelta(days=90),
            closedate=AS_OF_DT + timedelta(days=30 + i * 3),
            stage_id="s3" if i < 9 else "s2",
            stage_label="Procurement & Legal" if i < 9 else "Technical Validation",
            pipeline_id="enterprise",
            owner_id=str(500 + (i % 30)),
            owner_email=f"ent_ae_{i % 30:02d}@scale500.test",
            segment="Strategic" if raw_amt >= 400000 else "Enterprise",
            company_id=f"c50{i % 15}",
            custom_fields={
                "deal_currency_code": cc,
                "amount_in_home_currency": str(home_amt),
                "region": "NA" if cc == "USD" else "EMEA",
            },
        ))
    return ArchetypeSpec(
        name="enterprise_500p",
        summary="500-person enterprise scale-up (200+ custom props, $150K-$850K ACV, multi-currency)",
        active_pipeline_id="enterprise",
        pipelines=[{"id": "enterprise", "label": "Enterprise Global", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"enterprise": stages},
        reps=reps,
        companies=companies,
        deals=deals,
        deal_properties=props,
        expected_question_ids=frozenset({"multi_currency"}),
        expected_adaptive_band_spread=True,
        expected_surviving_properties=frozenset({
            "hs_analytics_source",
            "net_new_arr",
            "product_line",
            "region",
            "sales_motion",
            "segment",
            "territory",
            "use_case",
        }),
        forbidden_pii_properties=frozenset({"customer_email", "billing_addr", "call_transcript"}),
    )


def _intl_eu_gbp() -> ArchetypeSpec:
    """International non-US scale-up: EUR currency, UK/Germany companies, Apr 1 FY."""
    stages = [
        {"id": "qual", "label": "Qualified", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.3"}},
        {"id": "won", "label": "Closed Won", "displayOrder": 1, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "lost", "label": "Closed Lost", "displayOrder": 2, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": f"6{i}", "email": f"eu{i}@intl.test", "name": f"EMEA Rep {i}"}
        for i in range(4)
    ]
    companies = [
        {"hubspot_id": "c600", "name": "Berlin GmbH", "industry": "MANUFACTURING",
         "numberofemployees": 400, "city": "Berlin", "state": "", "country": "Germany", "postal_code": "10115", "custom_fields": {}},
        {"hubspot_id": "c601", "name": "London Fin Ltd", "industry": "FINANCIAL_SERVICES",
         "numberofemployees": 600, "city": "London", "state": "", "country": "United Kingdom", "postal_code": "EC2N", "custom_fields": {}},
    ]
    props = [_prop("deal_currency_code", "Currency", ptype="string", custom=False)]
    deals = []
    for i in range(24):
        won = i % 3 != 2
        close_dt = AS_OF_DT - timedelta(days=5 + i * 10)
        cid = "c600" if i % 2 == 0 else "c601"
        deals.append(_make_deal(
            str(6000 + i),
            name=f"EMEA Deal {i}",
            amount=22000 + (i % 4) * 18000,
            createdate=close_dt - timedelta(days=42),
            closedate=close_dt,
            stage_id="won" if won else "lost",
            stage_label="Closed won" if won else "Closed lost",
            owner_id=f"6{i % 4}",
            owner_email=f"eu{i % 4}@intl.test",
            company_id=cid,
            company_industry="MANUFACTURING" if cid == "c600" else "FINANCIAL_SERVICES",
            company_size=400 if cid == "c600" else 600,
            custom_fields={"deal_currency_code": "EUR"},
        ))
    return ArchetypeSpec(
        name="intl_eu_gbp",
        summary="International EU/UK org (EUR, non-US countries, Apr 1 FY)",
        active_pipeline_id="default",
        pipelines=[{"id": "default", "label": "EMEA Sales", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"default": stages},
        reps=reps,
        companies=companies,
        deals=deals,
        deal_properties=props,
        fy_start_month=4,
    )


def _dirty_migration() -> ArchetypeSpec:
    """Dirty CRM migration: bulk import date, negative cycles, missing amounts, junk stages, bot owners."""
    stages = [
        {"id": "open_s", "label": "Working", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.3"}},
        {"id": "dup_stage", "label": "Closed - Duplicate", "displayOrder": 1, "metadata": {"isClosed": "true", "probability": "0.0"}},
        {"id": "dq_stage", "label": "Disqualified", "displayOrder": 2, "metadata": {"isClosed": "true", "probability": "0.0"}},
        {"id": "won", "label": "Closed Won", "displayOrder": 3, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "lost", "label": "Closed Lost", "displayOrder": 4, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [
        {"hubspot_owner_id": "70", "email": "ae@dirty.test", "name": "Real AE"},
        {"hubspot_owner_id": "71", "email": "revops@dirty.test", "name": "RevOps Admin"},
        {"hubspot_owner_id": "72", "email": "hubspot-bot@dirty.test", "name": "Integration Bot"},
    ]
    import_day = datetime(2026, 11, 15, 12, 0, tzinfo=TZ)
    deals = []
    for i in range(26):
        if i < 4:
            sid, slabel = ("dup_stage", "Closed - Duplicate") if i < 2 else ("dq_stage", "Disqualified")
            amt: int | None = 20000
            cdate = import_day
            cldate = AS_OF_DT - timedelta(days=10)
        elif i < 20:
            sid, slabel = "won", "Closed won"
            amt = None if i < 10 else 30000 + i * 2000  # 6 won deals missing amount
            cdate = import_day if i < 18 else AS_OF_DT - timedelta(days=50)
            cldate = AS_OF_DT - timedelta(days=8 + i)  # negative cycle for imported deals
        else:
            sid, slabel = "lost", "Closed lost"
            amt = 25000
            cdate = AS_OF_DT - timedelta(days=40)
            cldate = AS_OF_DT - timedelta(days=6)
        deals.append(_make_deal(
            str(7000 + i),
            name=f"Migrated Deal {i}",
            amount=amt,
            createdate=cdate,
            closedate=cldate,
            stage_id=sid,
            stage_label=slabel,
            owner_id="70",
            owner_email="ae@dirty.test",
        ))
    return ArchetypeSpec(
        name="dirty_migration",
        summary="Dirty CRM migration (bulk import dates, negative cycles, missing amounts, junk stages)",
        active_pipeline_id="default",
        pipelines=[{"id": "default", "label": "Migrated Sales", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"default": stages},
        reps=reps,
        companies=[],
        deals=deals,
        deal_properties=[],
        expected_question_ids=frozenset({"excluded_stages"}),
        expected_hygiene_substrings=(
            "createdate after closedate",
            "missing amount values",
            "share createdate",
        ),
    )


def _restricted_rep() -> ArchetypeSpec:
    """Permission-restricted user-level OAuth: single-rep slice, no company scope (403)."""
    stages = [
        {"id": "disc", "label": "Discovery", "displayOrder": 0, "metadata": {"isClosed": "false", "probability": "0.2"}},
        {"id": "won", "label": "Closed Won", "displayOrder": 1, "metadata": {"isClosed": "true", "probability": "1.0"}},
        {"id": "lost", "label": "Closed Lost", "displayOrder": 2, "metadata": {"isClosed": "true", "probability": "0.0"}},
    ]
    reps = [{"hubspot_owner_id": "80", "email": "rep_only@restricted.test", "name": "Scoped Rep"}]
    deals = []
    for i in range(14):
        won = i < 8
        close_dt = AS_OF_DT - timedelta(days=6 + i * 11)
        deals.append(_make_deal(
            str(8000 + i),
            name=f"Rep Deal {i}",
            amount=18000 + i * 4000,
            createdate=close_dt - timedelta(days=22),
            closedate=close_dt,
            stage_id="won" if won else "lost",
            stage_label="Closed won" if won else "Closed lost",
            owner_id="80",
            owner_email="rep_only@restricted.test",
        ))
    for i in range(5):
        deals.append(_make_deal(
            str(8500 + i),
            name=f"Rep Open {i}",
            amount=32000,
            createdate=AS_OF_DT - timedelta(days=12),
            closedate=AS_OF_DT + timedelta(days=14),
            stage_id="disc",
            stage_label="Discovery",
            owner_id="80",
            owner_email="rep_only@restricted.test",
        ))
    return ArchetypeSpec(
        name="restricted_rep",
        summary="Permission-restricted user-level rep (single-rep slice, no Companies scope)",
        active_pipeline_id="default",
        pipelines=[{"id": "default", "label": "Sales Pipeline", "first_pass_deals": len(deals)}],
        stages_by_pipeline={"default": stages},
        reps=reps,
        companies=[],
        deals=deals,
        deal_properties=[],
        company_access=False,
    )


_BUILDERS = {
    "seed_7p": _seed_7p,
    "plg_smb": _plg_smb,
    "midmarket_50p": _midmarket_50p,
    "non_saas_agency": _non_saas_agency,
    "enterprise_500p": _enterprise_500p,
    "intl_eu_gbp": _intl_eu_gbp,
    "dirty_migration": _dirty_migration,
    "restricted_rep": _restricted_rep,
}

ALL_ARCHETYPE_NAMES: tuple[str, ...] = tuple(_BUILDERS)


def build_archetype(name: str) -> ArchetypeSpec:
    return _BUILDERS[name]()


def build_profiler_inputs(spec: ArchetypeSpec) -> dict[str, Any]:
    """Convert an ArchetypeSpec into kwargs for packages.semantic_profile.profile_portal()."""
    stages = _stage_map_for(spec.stages_by_pipeline[spec.active_pipeline_id])
    return {
        "deals": spec.deals,
        "companies": spec.companies,
        "reps": spec.reps,
        "pipelines": spec.pipelines,
        "stages": stages,
        "forecasts": spec.forecasts,
        "field_catalog": _field_catalog_from_props(spec.deal_properties, spec.deals),
        "active_pipeline_id": spec.active_pipeline_id,
        "as_of": AS_OF_DATE,
    }


class MockHubSpotPortal:
    """Offline httpx.MockTransport serving any ArchetypeSpec via HubSpot user-level APIs."""

    def __init__(self, spec: ArchetypeSpec):
        self.spec = spec
        self.requests: list[tuple[str, str]] = []
        self._hs_deals = [self._to_hs_deal(d) for d in spec.deals]
        self._deals_by_id = {d["id"]: d for d in self._hs_deals}
        self._hs_companies = {
            str(c["hubspot_id"]): {
                "id": str(c["hubspot_id"]),
                "properties": {
                    "name": c.get("name"),
                    "industry": c.get("industry"),
                    "numberofemployees": str(c["numberofemployees"]) if c.get("numberofemployees") is not None else None,
                    "city": c.get("city"),
                    "state": c.get("state"),
                    "country": c.get("country"),
                    "zip": c.get("postal_code"),
                    "hs_lastmodifieddate": _iso(AS_OF_DT),
                },
            }
            for c in spec.companies
        }

    @staticmethod
    def _to_hs_deal(d: dict[str, Any]) -> dict[str, Any]:
        props: dict[str, Any] = {
            "hs_object_id": str(d["hubspot_id"]),
            "dealname": d["dealname"],
            "pipeline": d["pipeline_id"],
            "dealstage": d["dealstage_id"],
            "hubspot_owner_id": d["owner_id"],
            "createdate": _iso(d["createdate"]),
            "hs_lastmodifieddate": _iso(AS_OF_DT),
        }
        if d.get("amount") is not None:
            props["amount"] = str(d["amount"])
        if d.get("closedate") is not None:
            props["closedate"] = _iso(d["closedate"])
        if d.get("dealtype"):
            props["dealtype"] = d["dealtype"]
        if d.get("segment"):
            props["segment"] = d["segment"]
        for k, v in (d.get("custom_fields") or {}).items():
            props[k] = str(v)
        row: dict[str, Any] = {"id": str(d["hubspot_id"]), "properties": props}
        if d.get("primary_company_id"):
            cid = str(d["primary_company_id"])
            row["associations"] = {
                "companies": {"results": [{"id": cid, "type": "deal_to_company"}]}
            }
        return row

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        self.requests.append((request.method, path))

        if path.startswith("/crm/pipelines/2026-09/deals/") and path.endswith("/stages"):
            pid = path.split("/")[5]
            stages = self.spec.stages_by_pipeline.get(pid) or next(iter(self.spec.stages_by_pipeline.values()))
            return httpx.Response(200, json={"results": stages})

        if path.startswith("/crm/pipelines/2026-09/deals/") or path.startswith("/crm/v3/pipelines/deals/"):
            pid = path.split("/")[-1]
            stages = self.spec.stages_by_pipeline.get(pid) or next(iter(self.spec.stages_by_pipeline.values()))
            return httpx.Response(200, json={"stages": stages})

        if path in {"/crm/pipelines/2026-09/deals", "/crm/v3/pipelines/deals"}:
            return httpx.Response(200, json={
                "results": [
                    {"id": p["id"], "label": p["label"], "displayOrder": idx,
                     "stages": self.spec.stages_by_pipeline.get(p["id"], [])}
                    for idx, p in enumerate(self.spec.pipelines)
                ]
            })

        if path in {"/crm/owners/2026-09", "/crm/v3/owners"}:
            if params.get("archived") == "true":
                return httpx.Response(200, json={"results": []})
            return httpx.Response(200, json={
                "results": [
                    {"id": r["hubspot_owner_id"], "email": r["email"],
                     "firstName": r["name"].split()[0], "lastName": " ".join(r["name"].split()[1:])}
                    for r in self.spec.reps
                ]
            })

        if path in {"/crm/properties/2026-09/deals", "/crm/v3/properties/deals"}:
            return httpx.Response(200, json={"results": self.spec.deal_properties})

        if path in {"/crm/properties/2026-09/companies", "/crm/v3/properties/companies"}:
            if not self.spec.company_access:
                return httpx.Response(403, json={"message": "Missing crm.schemas.companies.read"})
            return httpx.Response(200, json={"results": self.spec.company_properties})

        if path in {
            "/crm/properties/2026-09/line_items", "/crm/properties/2026-09/products",
            "/crm/properties/2026-09/quotes", "/crm/properties/2026-09/forecasts",
            "/crm/v3/properties/line_items", "/crm/v3/properties/products",
            "/crm/v3/properties/quotes", "/crm/v3/properties/forecasts",
        }:
            return httpx.Response(403, json={"message": "Scope not granted"})

        if path in {"/crm/objects/2026-09/deals/search", "/crm/v3/objects/deals/search"}:
            body = json.loads(request.content)
            last_id = 0
            pipe_filter: str | None = None
            for grp in body.get("filterGroups") or []:
                for flt in grp.get("filters") or []:
                    if flt.get("propertyName") == "hs_object_id" and flt.get("operator") == "GT":
                        last_id = int(flt["value"])
                    if flt.get("propertyName") == "pipeline" and flt.get("operator") == "EQ":
                        pipe_filter = str(flt["value"])
            matched = [
                {"id": d["id"], "properties": d["properties"]}
                for d in sorted(self._hs_deals, key=lambda r: int(r["id"]))
                if int(d["id"]) > last_id and (pipe_filter is None or d["properties"]["pipeline"] == pipe_filter)
            ]
            limit = int(body.get("limit") or 200)
            return httpx.Response(200, json={"total": len(matched), "results": matched[:limit]})

        if path in {"/crm/objects/2026-09/deals", "/crm/v3/objects/deals"}:
            limit = int(params.get("limit") or 100)
            start = int(params.get("after") or 0)
            include_assocs = "companies" in (params.get("associations") or "")
            batch = self._hs_deals[start:start + limit]
            rows = [
                {"id": d["id"], "properties": d["properties"],
                 **({"associations": d["associations"]} if include_assocs and "associations" in d else {})}
                for d in batch
            ]
            payload: dict[str, Any] = {"results": rows}
            if start + limit < len(self._hs_deals):
                payload["paging"] = {"next": {"after": str(start + limit)}}
            return httpx.Response(200, json=payload)

        if path in {"/crm/objects/2026-09/deals/batch/read", "/crm/v3/objects/deals/batch/read"}:
            body = json.loads(request.content)
            ids = [str(item["id"]) for item in body["inputs"]]
            rows = []
            for did in ids:
                d = self._deals_by_id[did]
                props = d["properties"]
                rows.append({
                    "id": did,
                    "properties": props,
                    "propertiesWithHistory": {
                        "dealstage": [{"timestamp": props["createdate"], "value": props["dealstage"], "sourceType": "CRM_UI"}],
                        **({"amount": [{"timestamp": props["createdate"], "value": props["amount"], "sourceType": "CRM_UI"}]}
                           if "amount" in props else {}),
                    },
                })
            return httpx.Response(200, json={"status": "COMPLETE", "results": rows})

        if (
            path.startswith(("/crm/objects/2026-09/deals/", "/crm/v4/objects/deals/"))
            and path.endswith("/associations/companies")
        ):
            if not self.spec.company_access:
                return httpx.Response(403, json={"message": "Missing company scope"})
            did = path.split("/")[5]
            d = self._deals_by_id.get(did) or {}
            assoc = ((d.get("associations") or {}).get("companies") or {}).get("results") or []
            return httpx.Response(200, json={
                "results": [
                    {"toObjectId": int(a["id"].lstrip("c") or 0) if a["id"].isdigit() else a["id"],
                     "associationTypes": [{"category": "HUBSPOT_DEFINED", "typeId": 5, "label": "Primary"}]}
                    for a in assoc
                ]
            })

        if path in {"/crm/objects/2026-09/companies", "/crm/v3/objects/companies"}:
            if not self.spec.company_access:
                return httpx.Response(403, json={"message": "Missing company scope"})
            return httpx.Response(200, json={"results": list(self._hs_companies.values())})

        if path in {"/crm/objects/2026-09/companies/batch/read", "/crm/v3/objects/companies/batch/read"}:
            if not self.spec.company_access:
                return httpx.Response(403, json={"message": "Missing company scope"})
            body = json.loads(request.content)
            ids = [str(item["id"]) for item in body["inputs"]]
            return httpx.Response(200, json={
                "status": "COMPLETE",
                "results": [self._hs_companies[cid] for cid in ids if cid in self._hs_companies],
            })

        if path in {
            "/crm/objects/2026-09/line_items", "/crm/objects/2026-09/products",
            "/crm/objects/2026-09/quotes", "/crm/objects/2026-09/forecasts",
            "/crm/objects/2026-09/goal_targets", "/crm/objects/2026-09/goal_targets/search",
            "/crm/v3/objects/line_items", "/crm/v3/objects/products",
            "/crm/v3/objects/quotes", "/crm/v3/objects/forecasts",
        }:
            return httpx.Response(403, json={"message": "Scope not granted"})

        if path in {"/account-info/2026-09/details", "/account-info/v3/details"}:
            return httpx.Response(200, json={"timeZone": "America/Chicago", "companyCurrency": "USD", "portalId": 999001})

        raise AssertionError(f"Unexpected HubSpot request in MockHubSpotPortal: {request.method} {path} {params}")
