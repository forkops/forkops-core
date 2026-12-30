"""PostgreSQL 16+ integration tests for ForkOps 17 M3 (Rulebook versioning, Run lineage, Override forks).

Tests BOTH:
  1. Graceful backwards-compatible operation on pre-0010 databases.
  2. Full persistence & immutability with the `0010_rulebook_lineage_overrides.sql` schema
     (`workspace_rulebook_versions`, `package_runs` lineage columns, `workspace_package_versions.overrides`,
     and `forkops push` / `forkops pull` Git <-> Postgres lossless round-trip).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from forkops_core.auth.local import LocalSingleTenantAuthProvider
from forkops_core.cli.main import main as cli_main
from forkops_core.db.reader import Reader
from forkops_core.db.store import Store
from forkops_core.mcp.executor import execute_package, get_recorded_run
from forkops_core.mcp.semantic_service import (
    get_rulebook_version,
    list_rulebook_versions,
    save_workspace_profile,
)
from forkops_core.packages.compiler import spec_to_dir
from forkops_core.packages.overrides import (
    compute_spec_overrides,
    dump_rules_yaml,
    load_overrides_yaml,
    load_rules_yaml,
)
from forkops_core.packages.store import PackageStore
from forkops_core.protocols.auth import ActorContext

# Mirrors `@sql-migrations` `sql/0010_rulebook_lineage_overrides.sql` contract idempotently
# so M3 integration tests validate full 0010 DB paths both before and after branch integration.
_SCHEMA_0010_DDL = """
CREATE TABLE IF NOT EXISTS public.workspace_rulebook_versions (
  team_id uuid NOT NULL,
  version integer NOT NULL CHECK (version >= 1),
  profile jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(profile) = 'object'),
  shared_rules jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(shared_rules) = 'array'),
  note text,
  created_by text,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (team_id, version),
  FOREIGN KEY (team_id) REFERENCES public.workspaces(team_id) ON DELETE CASCADE
);

DROP TRIGGER IF EXISTS immutable_workspace_rulebook_versions ON public.workspace_rulebook_versions;
CREATE TRIGGER immutable_workspace_rulebook_versions
  BEFORE UPDATE OR DELETE ON public.workspace_rulebook_versions
  FOR EACH ROW
  EXECUTE FUNCTION forkops_internal.immutable_row();

ALTER TABLE public.package_runs
  ADD COLUMN IF NOT EXISTS rulebook_version integer
    CHECK (rulebook_version IS NULL OR rulebook_version >= 1),
  ADD COLUMN IF NOT EXISTS parent_package_version text,
  ADD COLUMN IF NOT EXISTS applied_rules_digest text,
  ADD COLUMN IF NOT EXISTS rule_impacts jsonb;

ALTER TABLE public.workspace_package_versions
  ADD COLUMN IF NOT EXISTS overrides jsonb
    CHECK (overrides IS NULL OR jsonb_typeof(overrides) = 'object');
"""


def _shared_amount_rule() -> dict:
    return {
        "id": "annualize_multiyear",
        "label": "Annualize multi-year deals",
        "step": "amount",
        "enabled": True,
        "when": {"field": "dealtype", "op": "eq", "value": "multi_year"},
        "adjust": {"multiply": 0.5},
        "reason": "Normalize 2-year TCV to ARR",
        "owner": "revops@acme.test",
    }


def test_m3_graceful_pre_0010_compatibility(pg_conn):
    """On a DB without 0010 columns/tables, Rulebook/Store/Run lineage degrade cleanly."""
    team_id = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name="Pre0010 Co")
    actor = ActorContext(team_id=team_id, actor_role="owner", actor_email="owner@pre.test", actor_user_id=uuid4())
    writer = Reader(pg_conn, team_id, actor=actor)

    saved = save_workspace_profile(writer, fiscal_year_start_month=1, currency_code="USD", confirm=True)
    assert saved["saved"] is True
    assert saved["fiscal_year_start_month"] == 1

    pstore = PackageStore(pg_conn, team_id)
    v1 = pstore.save_version(
        name="pre_fork",
        definition={"schema_version": 2, "title": "Pre Fork", "summary": "Test", "extends": "sales_analytics@v1"},
        definition_yaml="schema_version: 2\ntitle: Pre Fork\n",
        overrides={"override_schema_version": 1, "config_overrides": {"min_deal_amount": 5000}},
        created_by="owner@pre.test",
    )
    assert v1["version"] == "v1"

    rid = pstore.record_run(
        package="pre_fork",
        version="v1",
        outputs=[{"id": "kpi", "rows": [{"val": 1}]}],
        rulebook_version=1,
        parent_package_version="sales_analytics@v1",
        applied_rules_digest="a" * 64,
        rule_impacts={"p50_delta": 0},
    )
    rec = get_recorded_run(writer, str(rid))
    assert rec["package_name"] == "pre_fork"


def test_m3_rulebook_versions_lineage_and_overrides_on_0010_postgres(pg_conn):
    """Full 0010 Postgres integration: immutable Rulebook versions, run lineage, and overrides JSONB."""
    pg_conn.execute(_SCHEMA_0010_DDL)
    team_id = uuid4()
    owner_uid = uuid4()
    Store(pg_conn, team_id).ensure_workspace(name="Rulebook Co")
    actor = ActorContext(team_id=team_id, actor_role="owner", actor_email="revops@acme.test", actor_user_id=owner_uid)
    writer = Reader(pg_conn, team_id, actor=actor)

    # 1. Save Rulebook v1 and v2 -> immutable append-only rows + synced workspace_semantic_profile
    r1 = save_workspace_profile(
        writer,
        fiscal_year_start_month=2,
        revenue_field="amount",
        close_date_field="custom_fields.recognition_date",
        currency_code="USD",
        excluded_deal_types=["renewal"],
        segments={"enterprise": {"label": "Enterprise", "min_amount": 100000}},
        shared_rules=[],
        note="Initial FY27 Rulebook",
        confirm=True,
    )
    assert r1["rulebook_version"] == 1
    assert r1["close_date_field"] == "custom_fields.recognition_date"
    assert r1["excluded_deal_types"] == ["renewal"]

    r2 = save_workspace_profile(
        writer,
        shared_rules=[_shared_amount_rule()],
        note="Add multi-year ARR rule",
        confirm=True,
    )
    assert r2["rulebook_version"] == 2
    assert len(r2["shared_rules"]) == 1
    assert r2["shared_rules"][0]["id"] == "annualize_multiyear"
    assert r2["close_date_field"] == "custom_fields.recognition_date"  # Preserved across versions!

    versions = list_rulebook_versions(writer)
    assert [v["version"] for v in versions] == [2, 1]
    assert get_rulebook_version(writer, version=1)["shared_rules"] == []
    assert len(get_rulebook_version(writer, version=2)["shared_rules"]) == 1

    # Immutable trigger rejects UPDATE and DELETE on workspace_rulebook_versions!
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        with pg_conn.transaction():
            pg_conn.execute(
                "UPDATE public.workspace_rulebook_versions SET note = 'Tampered' WHERE team_id = %s AND version = 1",
                (team_id,),
            )
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        with pg_conn.transaction():
            pg_conn.execute(
                "DELETE FROM public.workspace_rulebook_versions WHERE team_id = %s AND version = 1",
                (team_id,),
            )

    # 2. Seed deals & run sales_analytics via execute_package -> verify full `package_runs` lineage!
    pg_conn.execute(
        """
        INSERT INTO public.deals
          (team_id, hubspot_id, dealname, amount, dealstage_id, dealstage, pipeline_id,
           closedate, createdate, owner_email, dealtype, revenue_fields)
        VALUES
          (%s, 'd1', 'New Logo', 100000, 'closedwon', 'Closed won', 'default', %s, %s, 'maya@acme.test', 'newbusiness', '{"amount":"100000"}'::jsonb),
          (%s, 'd2', 'Multi-Year', 200000, 'closedwon', 'Closed won', 'default', %s, %s, 'maya@acme.test', 'multi_year', '{"amount":"200000"}'::jsonb),
          (%s, 'd3', 'Renewal Excluded', 50000, 'closedwon', 'Closed won', 'default', %s, %s, 'maya@acme.test', 'renewal', '{"amount":"50000"}'::jsonb)
        """,
        (
            team_id, datetime(2026, 11, 10, 12, tzinfo=UTC), datetime(2026, 10, 1, 12, tzinfo=UTC),
            team_id, datetime(2026, 11, 12, 12, tzinfo=UTC), datetime(2026, 10, 2, 12, tzinfo=UTC),
            team_id, datetime(2026, 11, 14, 12, tzinfo=UTC), datetime(2026, 10, 3, 12, tzinfo=UTC),
        ),
    )

    res = execute_package(
        writer,
        package="sales_analytics",
        params={"period": "FY27 Q4", "as_of": "2026-11-18"},
        include_ui=False,
        writer=writer,
    )
    run_id = res["structured_content"]["run_id"]
    assert run_id is not None
    stored_run = get_recorded_run(writer, run_id)
    assert stored_run["rulebook_version"] == 2
    assert len(stored_run["applied_rules_digest"]) == 64
    assert isinstance(stored_run["rule_impacts"], list)
    assert stored_run["rule_impacts"][0]["id"] == "annualize_multiyear"
    assert stored_run["rule_impacts"][0]["deals_affected"] == 1

    # 3. Persist sparse `overrides` JSONB alongside compiled `definition` in `workspace_package_versions`
    pstore = PackageStore(pg_conn, team_id)
    fork_spec = {
        "schema_version": 2,
        "title": "Acme Sales Analytics",
        "summary": "Custom thresholds",
        "extends": "sales_analytics@v1",
        "config": {"thresholds": {"status_thresholds": {"on_track": 1.05, "watch": 0.92}}},
    }
    saved_v1 = pstore.save_version(
        name="acme_pulse",
        definition=fork_spec,
        definition_yaml="schema_version: 2\ntitle: Acme Sales Analytics\n",
        created_by="revops@acme.test",
    )
    assert saved_v1["version"] == "v1"
    loaded = pstore.get_version("acme_pulse", "v1")
    assert loaded is not None
    assert isinstance(loaded["overrides"], dict)
    assert loaded["overrides"]["parent"] == "sales_analytics@v1"
    assert loaded["overrides"]["config_overrides"]["thresholds"]["status_thresholds"]["on_track"] == 1.05


def test_m3_cli_push_pull_roundtrips_overrides_and_rules_yaml(pg_database_url: str, tmp_path: Path):
    """Live PG CLI round-trip: `forkops push` persists overrides & rules, `forkops pull` restores them losslessly."""
    with psycopg.connect(pg_database_url, autocommit=True) as admin_conn:
        admin_conn.execute(_SCHEMA_0010_DDL)

    team_id = uuid4()
    with psycopg.connect(pg_database_url, autocommit=True) as conn:
        Store(conn, team_id).ensure_workspace(name="CLI M3 Co")

    fork_dir = tmp_path / "acme_fc_cli"
    spec_to_dir(
        {
            "schema_version": 2,
            "title": "Acme CLI Forecast",
            "summary": "Fork with custom config & rules.yaml",
            "extends": "sales_forecast@v1",
            "parent": "sales_forecast@v1",
            "config": {"past_due_factor": 0.55},
        },
        name="acme_fc_cli",
        version="v1",
        out_dir=fork_dir,
    )
    rules_in = [_shared_amount_rule()]
    (fork_dir / "rules.yaml").write_text(dump_rules_yaml(rules_in), encoding="utf-8")

    rc_push = cli_main([
        "push",
        str(fork_dir),
        "--note",
        "Push overrides + rules",
        "--database-url",
        pg_database_url,
        "--team-id",
        str(team_id),
    ])
    assert rc_push == 0
    assert (fork_dir / "overrides.yaml").is_file()

    # Verify DB row stores sparse overrides + rules inside definition
    with psycopg.connect(pg_database_url, autocommit=True, row_factory=psycopg.rows.dict_row) as conn:
        row = conn.execute(
            "SELECT definition, overrides FROM public.workspace_package_versions WHERE team_id = %s AND package_name = 'acme_fc_cli' AND version = 'v1'",
            (team_id,),
        ).fetchone()
        assert row is not None
        assert row["definition"]["rules"] == rules_in
        assert isinstance(row["overrides"], dict)
        assert row["overrides"]["config_overrides"]["past_due_factor"] == 0.55
        assert [r["id"] for r in row["overrides"]["rules_added"]] == ["annualize_multiyear"]

    # Pull into a fresh directory and verify `rules.yaml` and `overrides.yaml` round-trip losslessly!
    pulled_root = tmp_path / "pulled"
    rc_pull = cli_main([
        "pull",
        "acme_fc_cli",
        "--dir",
        str(pulled_root),
        "--database-url",
        pg_database_url,
        "--team-id",
        str(team_id),
    ])
    assert rc_pull == 0
    pulled_dir = pulled_root / "acme_fc_cli"
    assert load_rules_yaml(pulled_dir / "rules.yaml") == rules_in
    pulled_ov = load_overrides_yaml(pulled_dir / "overrides.yaml")
    assert pulled_ov is not None
    assert pulled_ov["config_overrides"]["past_due_factor"] == 0.55
    assert [r["id"] for r in pulled_ov["rules_added"]] == ["annualize_multiyear"]

    # Clean up workspace rows from shared session DB
    with psycopg.connect(pg_database_url, autocommit=True) as conn:
        with conn.transaction():
            conn.execute("SET LOCAL forkops.allow_workspace_cascade_delete = 'on'")
            conn.execute("DELETE FROM public.workspace_package_active WHERE team_id = %s", (team_id,))
            conn.execute("DELETE FROM public.workspaces WHERE team_id = %s", (team_id,))

    # Ensure LocalSingleTenantAuthProvider still imports cleanly (sanity check)
    assert LocalSingleTenantAuthProvider is not None
    assert compute_spec_overrides({}, {"config": {"a": 1}})["config_overrides"] == {"a": 1}
