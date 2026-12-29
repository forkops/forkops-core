"""ForkOps 07 §9 Golden Acceptance Suite for Official Package #1 (`sales_analytics@v1`).

Encodes 100% of the exact Decimal numeric, lineage, demo-history, coverage-vs-STLQ,
observed sales_trends, and observed where_we_win pins against disposable vanilla
PostgreSQL 16+ (`0001_core_v1.sql`) with zero legacy `public.quotas`, zero Google
Sheets OAuth, and zero live CRM credentials.
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from fixtures.fairharbor.generator import RNG_SEED, build_plan, verify_pins
from fixtures.fairharbor.section9_reshape import MEMBERS, seed_section9_workspace
from packages.sales_analytics.engine.compute import sales_trends, where_we_win
from packages.sales_analytics.engine.pulse_adapter import (
    load_package_config,
    run_coverage_vs_stlq,
    run_deal_lineage,
    run_quota_pacing,
    run_revenue_pulse,
)

from forkops_core.db.reader import QueryError, Reader
from forkops_core.packages import compile_and_verify, dir_to_spec, spec_to_dir

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_DIR = REPO_ROOT / "packages" / "sales_analytics"
DEMO_JSON = REPO_ROOT / "fixtures" / "fairharbor" / "revenue_pulse_demo.json"

CURRENT = {"quarter": "FY27 Q4", "scope": "fixture", "as_of": "2026-11-18"}

POST_APPLY_TEAM = {
    "quota": 1_250_000,
    "closed_won_to_date": 269_000,
    "remaining_quota": 981_000,
    "open_pipeline": 2_943_000,
    "coverage": 3.0,
    "stlq_quota": 1_180_000,
    "stlq_closed_won_to_date": 118_000,
    "stlq_remaining_quota": 1_062_000,
    "stlq_open_pipeline": 3_186_000,
    "stlq_coverage": 3.0,
    "coverage_delta": 0.0,
    "stlq_final_closed_won": 1_180_000,
    "stlq_final_attainment": 1.0,
    "stlq_conversion": 1 / 3,
    "implied_attainment": 1.0,
}


def _email(first_name: str) -> str:
    return f"{first_name}@fairharbor.example"


def _by_rep(result: dict) -> dict[str, dict]:
    return {row["rep"]: row for row in result["rows"]}


@pytest.fixture
def section9_reader(pg_conn) -> Reader:
    team_id = UUID(int=8)
    seed_section9_workspace(pg_conn, team_id)
    return Reader(pg_conn, team_id)


# ── 1. Quota Pacing (§9 Fixture Scope, as_of=2026-11-18, elapsed 18/92) ───────


@pytest.mark.parametrize(
    ("rep", "closed_won", "quota", "attainment_pct"),
    [
        (_email("maya"), Decimal(61_000), Decimal(250_000), 24.4),
        (_email("sam"), Decimal(52_000), Decimal(220_000), 23.6),
        (_email("jo"), Decimal(0), Decimal(180_000), 0.0),
        ("team", Decimal(113_000), Decimal(650_000), 17.4),
    ],
)
def test_section9_current_fixture_pacing(
    section9_reader: Reader,
    rep: str,
    closed_won: Decimal,
    quota: Decimal,
    attainment_pct: float,
):
    data = run_quota_pacing(section9_reader, **CURRENT)
    row = _by_rep(data)[rep]
    assert row["status"] == "ok"
    assert (row["closed_won"], row["quota"]) == (closed_won, quota)
    assert row["attainment_pct"] == attainment_pct
    assert row["elapsed_fraction"] == Decimal(18) / Decimal(92)
    assert float(row["pace"]) == pytest.approx((float(closed_won) / float(quota)) / (18 / 92))
    assert data["snapshot"]["is_demo"] is False
    assert data["freshness"]["hubspot_last_poll_at"]
    assert all(r["citation"] == "sales_analytics@v1" for r in data["rows"])


def test_section9_fixture_membership_unmatched_and_goal_change(section9_reader: Reader):
    data = run_quota_pacing(section9_reader, **CURRENT)
    team = data["team"]
    assert {m["name"] for m in team["members"]} == {"Maya Chen", "Sam Ortiz", "Jo Patel"}
    assert {m["email"] for m in team["members"]} == {_email(n) for n in ("maya", "sam", "jo")}
    assert (team["closed_won"], team["quota_total"]) == (Decimal(113_000), Decimal(650_000))
    assert {m["email"] for m in data["non_team_reps"]} == {
        _email(n) for n in ("priya", "marcus", "elena", "unmatched")
    }
    assert all(m["reason"] for m in data["non_team_reps"])

    # Unmatched rep is explicitly cannot_compute (never 0%), excluded from team
    missing = _by_rep(data)[_email("unmatched")]
    assert missing["status"] == "cannot_compute"
    assert missing["attainment_pct"] is None

    # Jo's $200,000 -> $180,000 goal revision is recorded in goal_changes / quota_changes
    assert any(
        (c["rep_email"], c["quarter"], c["old_amount"], c["new_amount"])
        == (_email("jo"), "FY27 Q4", Decimal(200_000), Decimal(180_000))
        for c in data["goal_changes"]
    )

    # Full dataset team quota total == $1,250,000
    full = run_quota_pacing(section9_reader, **(CURRENT | {"scope": "all"}))
    assert full["team"]["quota_total"] == Decimal(1_250_000)


def test_section9_demo_history_before_jo_quota_edit(section9_reader: Reader):
    data = run_quota_pacing(section9_reader, **(CURRENT | {"as_of": "2026-11-17"}))
    rows = _by_rep(data)
    assert data["snapshot"]["is_demo"] is True
    assert data["snapshot"]["label"] == "demo history"
    assert rows[_email("jo")]["quota"] == Decimal(200_000)
    assert data["team"]["quota_total"] == Decimal(670_000)
    team = rows["team"]
    assert (team["closed_won"], team["quota"], team["attainment_pct"]) == (
        Decimal(113_000),
        Decimal(670_000),
        16.9,
    )


@pytest.mark.parametrize(
    ("rep", "scope"),
    [(_email(n), "fixture") for n in ("maya", "sam", "jo", "unmatched")]
    + [("team", "fixture"), (_email("maya"), "all")],
)
def test_section9_deal_lineage_exact_reconciliation(section9_reader: Reader, rep: str, scope: str):
    args = CURRENT | {"scope": scope}
    row = _by_rep(run_quota_pacing(section9_reader, **args))[rep]
    lineage = run_deal_lineage(section9_reader, rep=rep, **args)
    assert lineage["definition_version"] == "sales_analytics@v1"
    assert lineage["status"] == row["status"]
    assert lineage["deals_total"] == lineage["closed_won"] == row["closed_won"]
    assert sum((d["amount"] for d in lineage["deals"]), Decimal(0)) == row["closed_won"]
    for deal in lineage["deals"]:
        assert deal["url"].startswith("https://app.hubspot.com/contacts/999000001/record/0-3/")
    names = [d["name"] for d in lineage["deals"]]
    if rep == _email("maya") and scope == "fixture":
        assert any("Initech" in name for name in names)
        assert all("Northwind" not in name for name in names)
    if rep == _email("sam"):
        assert any("Globex" in name for name in names)
    if rep == "team":
        assert len(lineage["team"]["members"]) == 3
        assert lineage["team"]["quota_total"] == Decimal(650_000)


# ── 2. Coverage vs STLQ & Post-Reshape Team Coverage Pins ─────────────────────


def test_section9_coverage_vs_stlq_and_post_reshape_pins(section9_reader: Reader):
    data = run_coverage_vs_stlq(section9_reader, quarter="FY27 Q4", as_of="2026-11-18")
    assert data["citation"] == "sales_analytics@v1"
    assert data["scope"] == "all"
    assert data["prior_quarter"] == "FY27 Q3"
    assert data["day_of_quarter"] == 18
    assert data["stlq_date"] == "2026-08-18"
    assert data["prior_quarter_end"] == "2026-10-31"
    assert data["snapshot"]["is_demo"] is False
    assert data["stlq_snapshot"]["is_demo"] is True
    assert data["stlq_snapshot"]["taken_at"] == "2026-08-18T06:00:00-05:00"
    assert data["stlq_final_snapshot"]["is_demo"] is True
    assert data["stlq_final_snapshot"]["taken_at"] == "2026-10-31T06:00:00-05:00"

    by_rep = {r["rep"]: r for r in data["rows"]}
    assert by_rep[_email("jo")]["quota"] == 180_000
    assert by_rep[_email("jo")]["stlq_quota"] == 190_000
    assert by_rep[_email("unmatched")]["status"] == "cannot_compute"

    # Exact post-reshape team coverage pins
    team = by_rep["team"]
    assert {k: team[k] for k in POST_APPLY_TEAM} == pytest.approx(POST_APPLY_TEAM)
    assert team["stlq_conversion_pct"] == 33.3
    assert team["stlq_final_attainment_pct"] == team["implied_attainment_pct"] == 100
    assert data["lineage"]["stlq_converted"]["amount"] == 1_062_000
    assert data["lineage"]["stlq_not_converted"]["amount"] == 2_124_000
    assert 2 <= team["coverage"] <= 4
    assert 2 <= team["stlq_coverage"] <= 4
    assert 0.95 <= team["stlq_final_attainment"] <= 1.05
    assert 0.20 <= team["stlq_conversion"] <= 0.40

    # Rep filter & unavailable prior quarter error
    maya_only = run_coverage_vs_stlq(section9_reader, quarter="FY27 Q4", as_of="2026-11-18", rep="Maya")
    assert len(maya_only["rows"]) == 1
    assert maya_only["rows"][0]["rep"] == MEMBERS[0]
    assert maya_only["lineage"]["open_pipeline"]["amount"] == pytest.approx(maya_only["rows"][0]["open_pipeline"])

    with pytest.raises(QueryError):
        run_coverage_vs_stlq(section9_reader, quarter="FY27 Q3", as_of="2026-10-31")


# ── 3. Observed Demo Revenue Pulse Trends & Where We Win Pins ─────────────────


def _load_demo_fixture() -> dict:
    data = json.loads(DEMO_JSON.read_text(encoding="utf-8"))
    for row in data["deals"]:
        for field in ("createdate", "closedate"):
            row[field] = datetime.fromisoformat(row[field]) if row[field] else None
    return data


def test_section9_observed_demo_sales_trends_pins():
    data = _load_demo_fixture()
    settings = load_package_config()
    result = sales_trends(data["deals"], date.fromisoformat(data["as_of"]), settings, data["portal_id"])
    assert len(result["rows"]) == 9
    for row in result["rows"][:7]:
        assert row["won_count"] == 0 and row["average_deal_size"] is None
    q3, q4 = result["rows"][-2:]
    assert (q3["won_count"], q3["won_amount"], q3["average_deal_size"], q3["median_deal_size"]) == (
        25,
        1_180_000,
        47_200,
        54_000,
    )
    assert (q4["won_count"], q4["won_amount"], q4["average_deal_size"], q4["median_deal_size"]) == (
        10,
        269_000,
        26_900,
        19_000,
    )
    assert q3["median_cycle_days"] is None and q4["median_cycle_days"] is None
    assert result["excluded_values"]["negative_cycle_count"] == 35
    assert result["headline"] == "Not enough data to assess sales cycle and deal size trends in FY27 Q3."


def test_section9_observed_demo_where_we_win_pins():
    data = _load_demo_fixture()
    settings = load_package_config()
    result = where_we_win(
        data["deals"],
        date.fromisoformat(data["as_of"]),
        settings,
        data["portal_id"],
        data["schema"],
        True,
    )
    overall = result["overall"]
    assert (overall["won_count"], overall["closed_count"], overall["won_amount"]) == (35, 71, 1_449_000)
    assert float(overall["win_rate_pct"]) == pytest.approx(49.29577464788732)
    assert overall["average_deal_size"] == 41_400
    assert (
        result["headline"]
        == "Strongest win rate is deal_size_band = $10–25k (100.0% on 14 deals, vs 49.3% overall); 3 dimensions are sparse or missing."
    )
    fields = {f["dimension"]: f for f in result["field_coverage"]}
    for field in ("deal_size_band", "deal_type", "owner", "company_industry", "company_size"):
        assert (fields[field]["filled_count"], fields[field]["deal_count"], fields[field]["filled_pct"]) == (
            71,
            71,
            100,
        )
    assert fields["original_source"]["filled_pct"] == 0 and fields["original_source"]["status"] == "sparse"
    assert fields["use_case"]["status"] == fields["sales_motion"]["status"] == "not found"

    industry = next(
        r for r in result["rows"] if r["dimension"] == "company_industry" and r["value"] == "BIOTECHNOLOGY"
    )
    assert (industry["won_count"], industry["closed_count"], industry["won_amount"]) == (7, 9, 259_000)
    sizes = {r["value"]: r for r in result["rows"] if r["dimension"] == "company_size"}
    for size, wins, closed, amount in [
        ("1000+", 16, 31, 751_000),
        ("200–999", 11, 22, 386_000),
        ("50–199", 7, 17, 252_000),
        ("<50", 1, 1, 60_000),
    ]:
        assert (sizes[size]["won_count"], sizes[size]["closed_count"], sizes[size]["won_amount"]) == (
            wins,
            closed,
            amount,
        )
    assert sizes["<50"]["win_rate"] is None
    assert sum(d["amount"] for d in result["lineage"] if d["dealstage"] == "Closed won") == 1_449_000


# ── 4. Unified Package Execution, Git Compilation, 4-Gate Verify & FairHarbor ─


def test_revenue_pulse_canonical_git_package_and_unified_bundle(section9_reader: Reader, tmp_path: Path):
    compiled = dir_to_spec(PACKAGE_DIR)
    assert compiled.name == "sales_analytics"
    assert compiled.version == "v1"
    assert compiled.tier == "L3"  # Official built-in engine under engine/*.py

    # 4-Gate Compile-Verify passes cleanly on live Postgres 16
    report = compile_and_verify(compiled.spec, reader=section9_reader)
    assert report.ok is True, report.diagnostics

    # Spec round-trip preserves compiled_spec_sha256 identically
    out_dir = tmp_path / "sales_analytics_rt"
    spec_to_dir(compiled.spec, name="sales_analytics", version="v1", out_dir=out_dir, context_yaml=compiled.context_yaml)
    recompiled = dir_to_spec(out_dir)
    assert recompiled.compiled_spec_sha256 == compiled.compiled_spec_sha256

    # Unified run_revenue_pulse bundle executes all sections deterministically
    bundle = run_revenue_pulse(section9_reader, quarter="FY27 Q4", as_of="2026-11-18", scope="fixture")
    assert bundle["citation"] == "sales_analytics@v1"
    assert bundle["sections"]["quota_pacing"]["team"]["quota_total"] == Decimal(650_000)
    assert bundle["sections"]["coverage_vs_stlq"]["rows"][-1]["coverage"] == pytest.approx(3.0)
    assert bundle["sections"]["forward_coverage"] is not None

    # Offline FairHarbor $15M TTM generator produces deterministic pins with zero HTTP calls
    plan = build_plan(random.Random(RNG_SEED))
    verify_pins(plan)
